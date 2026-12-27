# Glossary

Terms the app uses, in plain words, each linked to the docs that cover it. If a word in the UI is missing here, open an issue.

## Contents

- [A](#a)
- [C](#c)
- [D](#d)
- [E](#e)
- [F](#f)
- [G](#g)
- [H](#h)
- [I](#i)
- [J](#j)
- [K](#k)
- [L](#l)
- [M](#m)
- [N](#n)
- [O](#o)
- [P](#p)
- [Q](#q)
- [R](#r)
- [S](#s)
- [T](#t)
- [U](#u)
- [V](#v)
- [W](#w)
- [Y](#y)

## A

**Adaptive refresh** - RSS checking paced per feed by how it publishes, between the refresh interval and a maximum wait. On by default. [Configuration > Feed Refresh and Podping](configuration.md#feed-refresh-and-podping)

**Ad chapter** - A chapter MinusPod adds for a segment it left in the audio (kept by category action, or waiting for review) so a chapter-aware player can skip it. [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters)

**Ad Review** - The Patterns page tab that lists every detection across all feeds. You can confirm or reject them in one place, and each has a play button for the flagged audio. [Web Interface > Ad Review tab](web-interface.md#ad-review-tab)

**Ad Reviewer** - A second LLM stage that double-checks each planned cut and can confirm, adjust, reject, or resurrect a detection. On by default for new installs (upgraded installs keep their setting). It needs an LLM provider; System One and TypeSafe are not supported. [Configuration > Ad Reviewer](configuration.md#ad-reviewer)

**Addressing mode** - How the LLM names an ad's position: `timestamps` (it invents start and end times) or `segment_ids` (it names numbered transcript lines that MinusPod maps to exact times). The Ad addressing mode setting is experimental and `random` draws one per run. Each LLM-detected marker records its mode (`addressing_mode`) and the model's raw bounds (`llm_start`, `llm_end`). The stats API compares reviewer verdicts, correction rates and snap distance per mode. [Configuration > Ad Addressing Mode](configuration.md#ad-addressing-mode)

**Ads cut by AdSieve patterns (AdSieve)** - The Stats tile counting ads that an AdSieve pattern matched and that were cut. Each cut is logged once with the pattern's source as it was then, so a later sync or removal does not change the count. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**AdSieve (Beta)** - Shared ad patterns, called AdSieve patterns. Your instance can receive them, vote on them and submit its own. The old bundled community set is gone. [AdSieve (Beta)](adsieve.md), [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

**AdSieve ID (AdSieve)** - The ID the server gives an AdSieve pattern, shown in the pattern detail dialog of an AdSieve pattern. The server calls it the community ID. [AdSieve (Beta) > What it is](adsieve.md#what-it-is)

**AdSieve pattern** - A pattern that came from the AdSieve server, as opposed to one you made or imported. It shows the AdSieve source chip, can be voted on and can be protected from sync. [AdSieve (Beta) > What it is](adsieve.md#what-it-is)

**API token** - A long-lived `Authorization: Bearer mp_...` credential for scripts, created under Settings > Data and security > Security. It needs no CSRF header and has less authority than a session. [API & Webhooks > API tokens](api-and-webhooks.md#api-tokens)

**Archive mode** - A per-feed retention setting that keeps every processed episode indefinitely, ignoring the global retention window and the Reset all episodes action. Suits shows you never want swept, such as ones that stopped publishing. [Configuration > Per-feed retention](configuration.md#per-feed-retention)

**Audio analysis** - A pre-detection pass over the audio itself (volume shifts, transitions, silence) whose signals feed the detector and validator. [How It Works > Audio Analysis](how-it-works.md#audio-analysis)

**Audio cue** - A short, repeated sound a show plays around its ad breaks (a sting, a jingle). MinusPod can learn one as a template and use matches as hard evidence for ad boundaries. [Audio Cue Detection](audio-cues.md)

**Audio fingerprint** - A Chromaprint signature of a known ad, stored on a pattern next to its text. MinusPod matches it against new episodes by sound alone, with no transcript or LLM call, and measures where the ad starts and ends. It can be turned off, edited, played or deleted per pattern. [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints)

**Audiobookshelf sync** - An option that sends new episodes to an Audiobookshelf podcast library as they finish processing. One way, off by default. [Audiobookshelf Sync](audiobookshelf-sync.md)

**Authenticated feeds** - An optional key appended to feed URLs so only clients holding it can pull your processed feeds. [Security > Authenticated feeds](security-and-storage.md#authenticated-feeds-optional)

## C

**Cache hit rate** - Share of input tokens served from the prompt cache, computed as cache reads over input tokens. Shown on the Stats page per model, run and call; raw counts appear on hover. [Web Interface > LLM cost ledger](web-interface.md#llm-cost-ledger)

**Captions as transcript** - Using the video's own caption track as the episode transcript instead of running Whisper. Creator captions win over auto-generated ones, in the feed's language, and a global setting plus a per-feed override turn it on or off. A Reprocess with AI that you start yourself ignores captions and transcribes the audio. [YouTube Feeds > Transcripts and chapters](youtube-feeds.md#transcripts-and-chapters)

**Chapters** - Chapter markers MinusPod preserves or generates for the processed audio, served as Podcasting 2.0 JSON and embedded in the MP3 as ID3 frames. [How It Works > Chapter Generation](how-it-works.md#chapter-generation)

**Chapter regeneration** - Refreshing an episode's chapters on demand. Each attempt gets its own processing-history entry and usage record, plus an episode log when log storage is enabled. [How It Works > Chapter Generation](how-it-works.md#chapter-generation)

**Check readiness (AdSieve)** - The check that decides whether a pattern may be shared, run by the header Share button, Export and the Share tab. It returns Ready, Ready with warnings or Not ready with the reasons, and the tiers the pattern can use. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns), [Configuration > What the readiness check looks at](configuration.md#what-the-readiness-check-looks-at)

**Cleanup** - The Patterns page tab for approving, rejecting, and undoing suggested edits to learned patterns. These decisions change the pattern library, not audio already published. [Pattern Cleanup](pattern-cleanup.md#approve-reject-undo)

**Confidence** - The detector's certainty (0-100%) that a flagged region is an ad. Only detections at or above the cut threshold are removed; the rest stay in the audio for review. [Configuration > Ad Detection Settings](configuration.md#ad-detection-settings)

**Configuration Import / Export** - Exporting and restoring runtime global settings and feed configuration. It preserves episodes, history, metrics, and media. [Configuration Import / Export](configuration-import-export.md)

**Contaminated pattern** - A learned ad pattern that contains show content or other material that should not be matched as an ad. Pattern Cleanup can flag it for review; nothing changes until a suggestion is approved. [Pattern Cleanup](pattern-cleanup.md#suggestion-kinds)

**Cookies file** - An optional Netscape-format `cookies.txt` from a throwaway account that yt-dlp uses for videos that need a signed-in session. Stored on the data volume with mode 0600 and never logged. [YouTube Feeds > Cookies](youtube-feeds.md#cookies)

**Correction** - Your verdict on a detection: "Confirm" or "Not ad". Corrections train future detection for that feed and can trigger a recut. [Web Interface > Ad Review tab](web-interface.md#ad-review-tab)

**Corroboration** - Independent evidence from another detection stage, an overlapping marker, or a matched audio cue that backs an otherwise-uncertain detection, letting it cut instead of hold. Used by the cross-fetch differential stage to decide which candidates cut and which hold. [How It Works > Cross-Fetch Differential](how-it-works.md#cross-fetch-differential)

**Counted as an upvote (AdSieve)** - A submission result, and a Stats tile, for a pattern that AdSieve already had. Your copy counted as an upvote on the existing pattern instead of creating a new one. The server calls this result duplicate. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Coverage (audio fingerprint)** - The share of a stored fingerprint that was found in an episode, counting only points that carry information (silence and constant tones do not count). A match needs at least the minimum coverage setting. [Configuration > Audio fingerprinting](configuration.md#audio-fingerprinting)

**Cover art badge** - The small mark MinusPod adds to a feed's artwork so you can tell the processed feed apart from the original in a podcast app. Pass-through feeds get a grayscale version. [Configuration > Cover art badge](configuration.md#cover-art-badge)

**Cross-fetch differential** - Downloading an episode twice and comparing the copies; audio that differs between fetches was inserted by an ad server, not part of the show. Runs automatically on feeds that look DAI-served. [How It Works > Cross-Fetch Differential](how-it-works.md#cross-fetch-differential)

**Cue match** - A place in an episode where a learned audio cue template was found, shown with its score and how detection used it. [Audio Cues > Cue matches on an episode](audio-cues.md#cue-matches-on-an-episode)

**Cue-only** - The experimental per-feed Processing mode that cuts from cue pairs and previously learned ad patterns, with no LLM reading the transcript. Requires an enabled ad-break-start and an enabled ad-break-end template on the feed. [Audio Cue Detection > Cue-only preset](audio-cues.md#cue-only-preset)

**Cue pair** - Two bracketing template cues, an ad-break-start and an ad-break-end, that propose an ad span without the transcript. Each cue is included in the cut unless its removal option is off. Experimental, off by default. [Audio Cue Detection > Ad cutting](audio-cues.md#ad-cutting)

**Culvert (feed relay)** - A Beta feature that gives a server with no inbound access a public feed address through a relay. MinusPod connects out to the relay, so no port is opened. Turning it on turns Authenticated feeds on. [Culvert](culvert.md)

**Cut share limit** - The largest share of an episode that cuts with no supporting evidence may remove together, 50 percent by default. Past it, those cuts are held for review instead of cut. So a wrong-language transcript or a weak model cannot cut away too much of an episode. 0 turns it off. [Configuration > Cut share limit](configuration.md#cut-share-limit)

## D

**DAI (dynamic ad insertion)** - Ads spliced into the audio by the publisher's server at download time, so every download can carry a different ad load. The same episode can run 46 minutes on one fetch and 55 on the next. [How It Works > Cross-Fetch Differential](how-it-works.md#cross-fetch-differential)

**Defined pattern** - A user-created or AdSieve ad pattern. When its match's category resolves to Keep or Mark, the feed's Known ad patterns override decides what happens instead; by default it cuts the match. An auto-learned pattern is not defined and follows its category's action like any detection. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Delta sync (AdSieve)** - A sync that fetches only the changes since the saved position and saves progress as pages are applied. The server calls the catalog position a change sequence. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

**Deno** - The JavaScript runtime yt-dlp needs to solve YouTube's player challenges. Both images install a pinned, checksum-verified copy. [YouTube Feeds > Troubleshooting](youtube-feeds.md#troubleshooting)

**Detections Not Cut** - The episode page section listing regions the detector flagged but left in the audio: rejected by validation, below the confidence threshold, or vetoed by the reviewer. [How It Works > Post-Detection Validation](how-it-works.md#post-detection-validation)

**Deferred** - An episode parked because the LLM or transcription endpoint was unreachable. It retries automatically when the endpoint comes back, so the outage does not use up its retry budget. [Configuration > Offline Queue](configuration.md#offline-queue)

**Downvote (AdSieve)** - The vote on an AdSieve pattern that turns it off on this instance, keeps it off across syncs and asks for a reason. Pressing the active downvote undoes it. Needs Receive and contribute. [AdSieve (Beta) > Voting](adsieve.md#voting)

**Downvote reason (AdSieve)** - The reason a downvote asks for. The options are "It flags content that is not an ad", "Wrong sponsor", "Not an ad", "The text has other content mixed in" and "Something else". The Stats page counts them. [AdSieve (Beta) > Voting](adsieve.md#voting)

**Duplicate (AdSieve)** - A pattern whose text is 95 percent or more like one AdSieve already has. Sharing it counts as an upvote instead of a submission. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Duration filter** - A per-feed minimum or maximum RSS duration that skips automatic and just-in-time processing outside the range. Unknown durations remain eligible; manual reprocessing overrides the filter. [Configuration > Episode duration filters](configuration.md#episode-duration-filters)

**Differential hold** - An uncorroborated cross-fetch differential candidate: the two fetches measurably differ, but no other stage, overlap, or matched audio cue backs it as an ad. [How It Works > Cross-Fetch Differential](how-it-works.md#cross-fetch-differential)

**Dormant feed** - A feed no podcast app has fetched for the set number of days, so new episodes are no longer auto-processed until an app fetches it again. Off by default. [Configuration > Dormant feeds](configuration.md#dormant-feeds)

**Download history** - The History page's Downloads tab: one row per client download of episode audio, with time, client IP, optional location, subscriber label and client app. Repeat requests from one client within 15 minutes merge into one row, and rows are pruned after 90 days by default. [Download History](download-history.md)

**Download User-Agent override** - A per-feed download identifier in Feed settings > Advanced. Blank inherits the global string; cross-fetch still uses a different podcast client. [Configuration > Outbound Requests](configuration.md#outbound-requests)

**Description chapter trim** - A per-feed rule that cuts a span regardless of detection. The span starts at a description timestamp line or at a chapter (published or generated) whose title matches a pattern. The span runs to the end of the episode (from the first match) or, for every match, to the next chapter. Matching generated chapters queue one recut. [Configuration > Chapter trim](configuration.md#chapter-trim)

**Dry-run import plan** - The preview a bulk archive-import scan returns before anything is written. It shows every file matched to an episode, every rejected file with a reason, and the publish date each episode would get. Committing refuses if any file changed since the plan. [Local Feeds > Scan, then commit](local-feeds.md#scan-then-commit)

## E

**Edited badge (AdSieve)** - The badge on an AdSieve pattern you changed. An edited pattern keeps your text through syncs, and an AdSieve pattern can be shared only after you edit it, as a variant of the original. [AdSieve (Beta) > On the Patterns page](adsieve.md#on-the-patterns-page)

**Enclosure length** - The audio file size in bytes declared in an RSS item. MinusPod uses the processed file size after cutting and the publisher's declared size for unprocessed audio. [Podcasting 2.0 > Regenerated for the processed audio](podcasting-2.0.md#regenerated-for-the-processed-audio)

**Episode statuses** - *Discovered* (seen in the feed, not processed). An episode that was processed before and lost its audio to retention or Delete is also Discovered and carries an "Audio removed" chip. The other statuses are *Pending* (queued), *Processing* (running now), *Completed* (processed and in your feed), *Failed* (will retry), *Permanently failed* (out of retries), *Deferred* (waiting on an offline endpoint). [How It Works > Processing Queue](how-it-works.md#processing-queue)

## F

**Extra yt-dlp arguments** - A YouTube setting whose text is split like a shell command and added before MinusPod's own options on every yt-dlp call. Options that run programs, move files, read local files, change the JSON output or update the binary are rejected. [YouTube Feeds > yt-dlp](youtube-feeds.md#yt-dlp)

**Feed problems** - The System health list of feeds whose refresh failed 3 times in a row. Each row shows a plain reason, the last success, the next retry and a Refresh now button. [Configuration > Feed Refresh and Podping](configuration.md#feed-refresh-and-podping)

**Failover** - A standby LLM provider or transcriber that takes over a target (Provider A, Provider B, or the active transcriber). The switch happens when that target is unreachable, times out, or rejects the key, model, or billing. An automatic switch reverts after enough consecutive healthy health-probe checks; a manual one reverts on cancel. [Failover](failover.md)

**False-positive text** - Transcript text stored from a confirmed "Mark as Not Ad" correction, matched against future episodes of the same podcast to suppress similar text automatically. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Fingerprint** - An acoustic signature of a known ad, matched against new episodes without any transcript. One of the pattern types MinusPod learns from confirmed cuts. See Audio fingerprint. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Force recheck all** - Starts another review of every active learned pattern, including previously reviewed ones, and replaces their pending cleanup suggestions. Work proceeds in batches. [Pattern Cleanup > Force recheck](pattern-cleanup.md#force-recheck)

**Found by audio only** - An audio fingerprint match whose marker no other detection stage contributed to. The Stats page counts these. [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints)

**First pass (Pass 1)** - The main detection run over the freshly transcribed episode: patterns, cross-fetch, and the LLM reading the transcript in windows. [How It Works](how-it-works.md#how-it-works)

**Full check (gPodder sync)** - The comparison of every feed MinusPod serves with what it has pushed. It runs every set number of hours even when no change was recorded. A value of 0 turns it off. [gPodder Sync > When it runs](gpodder-sync.md#when-it-runs)

**Full sync (AdSieve)** - A sync that reads the whole catalog and removes patterns the server no longer lists. The first sync, a category, language or server URL change, Remove all and a stale position each cause one. A full sync skips removals that would delete more than half of your unprotected AdSieve patterns. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

## G

**Geo lookup** - An off-by-default option that sends public client IPs from download history to the ipwho.is service over HTTPS to show a city, region and country. Private and shared-address-space IPs are never sent. [Download History > Privacy](download-history.md#privacy)

**gPodder sync** - An option that pushes the feed URLs MinusPod serves to a gPodder server (oPodSync, gpodder.net or Podfetch) as subscriptions. Podcast apps that sync with that server then pick them up. One way, off by default. [gPodder Sync](gpodder-sync.md)

## H

**Health probe** - A periodic check that an LLM or transcription endpoint is usable. Failover uses probe results to detect outages and recover the original provider; fresh results are shared across queued episodes. [Failover > Health probes](failover.md#health-probes)

**Held for Review** - An ad that detection wanted to cut but a guard stopped. The audio stays intact until you approve or dismiss it. For the causes see [How It Works > Held for review](how-it-works.md#held-for-review); for the actions see [Web Interface > Held for Review](web-interface.md#held-for-review)

**Held remainder** - The part of a larger detection that stays held for review after a piece of it was cut or released. It inherits the original's reviewer proposal, which is dropped or clamped when it no longer overlaps the remainder. [Web Interface > Held for Review](web-interface.md#held-for-review)

**Hide private episodes** - A YouTube setting that drops playlist entries yt-dlp cannot see (private or deleted ones) instead of listing them as undownloadable episodes. On by default, with a per-feed override; turn it off when the cookies file belongs to an account that can watch them. [YouTube Feeds > Private and deleted episodes](youtube-feeds.md#private-and-deleted-episodes)

**Hold (queue)** - Any reason the queue is waiting rather than working. A rate-limit pause stops new claims outright; an offline-queue wait parks specific episodes while the rest keep processing. The status bar names which one applies, and `GET /api/v1/status` reports it in a `hold` block. A closed [processing schedule](configuration.md#processing-schedule) window also holds the queue (`processingSchedule`). [Configuration > Rate-Limit Hold](configuration.md#rate-limit-hold)

## I

**Import directory** - The user-managed folder for a local feed's archive import, `<data>/import/<slug>/`. You place audio and sidecar files there. A successful commit moves the audio out and deletes that episode's sidecars. A rejected or errored file's sidecars stay for you to fix and re-scan. [Local Feeds > Bulk import](local-feeds.md#bulk-import)

**Inserted ads override** - A segment action override row: what happens to a marker whose category resolves to Keep or Mark and that overlaps a measured cross-fetch differential region. Category, Remove (Default), Beep, Mark or Keep, globally and per feed. [Configuration > Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark)

## J

**Instance ID (AdSieve)** - The random private ID an instance uses to vote and submit to AdSieve. It is stored encrypted, shown on demand to a signed-in session, and the server keeps only a hash of it. [AdSieve (Beta) > The instance ID](adsieve.md#the-instance-id)

**JIT blocked user agent** - An entry in Settings > Data and security > Security > Agents that skip processing. A client whose User-Agent matches is redirected to the original audio for an unprocessed episode instead of starting a run. Download history's Block action adds `^` plus the client's first product token. [Configuration > Blocked user agents](configuration.md#blocked-user-agents-for-just-in-time-processing)

## K

**Keep action** - A per-category segment action that leaves a detected span in the audio untouched. [How It Works > Segment Categories](how-it-works.md#segment-categories)

**Known ad patterns override** - A segment action override row: what happens to a defined pattern's match whose category resolves to Keep or Mark. Category, Remove (Default), Beep, Mark or Keep, globally and per feed. [Configuration > Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark)

## L

**Library ID** - The `libraryId` the listening sync route returns. It changes when all listening data is cleared with `DELETE /api/v1/listening`, so a client can tell the server no longer holds what it sent. [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress)

**Light lane** - The admission lane for pass-through runs and standalone recuts, which need no transcription or AI call. It runs one job at a time and never waits behind, or holds up, a full job. [How It Works > Processing Queue](how-it-works.md#processing-queue)

**Listening sync** - The API route that stores each playback app's position, played mark and Up next list per episode and hands other devices what changed. MinusPod only stores the data and never acts on it. [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress)

**LLM fallback** - On a YouTube feed, running the normal LLM pipeline when SponsorBlock has no marks after the last probe. On by default, with a per-feed override. [YouTube Feeds > How processing works](youtube-feeds.md#how-processing-works)

**LLM window cap** - The longest single ad the LLM may report within one detection window; a longer one is discarded. The global Longest single LLM detection setting (also the name of this cap) defaults to 7 minutes (60 to 900 s). A feed's max ad duration cap or reject override raises it for that feed. [Configuration > Longest single LLM detection](configuration.md#longest-single-llm-detection)

**Local feed** - A podcast feed MinusPod builds and serves from your own audio files, with no upstream RSS feed behind it. Episodes run through the same ad-removal pipeline. Patterns from a local feed are not shared with AdSieve. [Local Feeds](local-feeds.md)

**Long-form playlist** - The channel uploads list without Shorts that a YouTube channel feed reads by default. Turn on Shorts for the feed to read the full list. [YouTube Feeds > Shorts and duration filters](youtube-feeds.md#shorts-and-duration-filters)

**Low ad yield** - The amber episode badge shown when a run removed far less ad time than the feed's recent average. The run must also have removed under 35 percent of the low end of its recent episodes. Usually a lightly filled DAI download, occasionally a missed ad. [Web Interface > Processing stats](web-interface.md#processing-stats)

## M

**Matched here (AdSieve)** - The Stats count of synced AdSieve patterns that have matched on this instance since the date the Stats counts start. Its tile is labeled Matched since and that date. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**MP3 stream copy** - An opt-in cut path that preserves source-coded MP3 audio outside splice transitions and falls back to re-encoding when the cut is incompatible or fails validation. [Configuration > Output audio](configuration.md#output-audio)

**MLX Whisper** - Whisper running on the Apple GPU through the `mlx-whisper` package, available only on Apple silicon Macs. It runs in the transcription helper process and is selected with `WHISPER_BACKEND=mlx-whisper`. [Transcription > MLX Whisper](transcription.md#mlx-whisper-apple-gpu)

**Mark action** - A segment action that leaves the audio intact and publishes a skippable chapter when chapters are enabled. Keep leaves the audio intact without an ad chapter. [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters)

**Not this ad (audio match)** - The button on a row in a pattern's Recent matches that sends a reject correction for that episode and marks the match. A rejected match stays in the history but no longer counts toward the pattern's matches or mean similarity. [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints)

**Multi-span Mark ad** - Selecting several transcript spans under one sponsor and saving each as a separate missed-ad correction. Each span must pass the minimum text length before saving starts. [Web Interface > Adding a New Ad](web-interface.md#adding-a-new-ad)

## N

**Neither (AdSieve)** - The consent choice that keeps this instance from contacting AdSieve. Patterns already on it keep working. Closing the first-run prompt counts as Neither. [AdSieve (Beta) > Your choice](adsieve.md#your-choice)

**Never matched (AdSieve)** - The Stats count of synced AdSieve patterns that have no match on record on this instance at any date. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Normalization** - A rule that maps sponsor name variants ("acme.com slash pod", "Acme Co") onto one sponsor so patterns and history stay tidy. [Web Interface > Sponsors and Normalizations](web-interface.md#sponsors-and-normalizations)

**Not ready (AdSieve)** - The Check readiness result for a pattern that cannot be shared, with the reasons listed. The Share tab then shows no Share button. The server calls a refusal rejected. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Not used (AdSieve)** - The label on an AdSieve pattern while Use AdSieve patterns to find ads is off. The pattern stays listed but is left out of matching, unless you protected it from sync. [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

## O

**Offline queue** - An opt-in hold that parks an episode when the LLM provider or Whisper endpoint is unreachable. It probes the service every few minutes and re-queues the episode once it answers. It does not stop the queue. Everything not waiting on that service keeps processing. [Configuration > Offline Queue](configuration.md#offline-queue)

**One-line pattern match** - A text pattern match that found only an ad's opening or closing line, so the span is only that line. When it is too short to cut, it is held as "Unverified pattern bounds" and the Ad Reviewer looks for the other end. The marker carries `pattern_open_edge` (`start` or `end`) for the end not yet placed. [How It Works > Held for Review](how-it-works.md#held-for-review)

**OPML** - A portable list of podcast subscriptions. Export all or selected feeds using their original URLs or MinusPod's ad-free URLs, then import the file into another podcast app. [Web Interface > OPML export](web-interface.md#opml-export)

**Opening window exclusion** - A global or per-feed number of seconds at the start of an episode during which ad markers are ignored. This keeps a show's opening cue from being cut as an ad. [Configuration > Detection Tuning](configuration.md#opening-window-exclusion)

**Outbound Requests** - The settings section holding the two User-Agent strings MinusPod sends: one for audio, artwork, and chapters, one for RSS. Editable, so a host that starts refusing ours needs no new release. [Configuration > Outbound Requests](configuration.md#outbound-requests)

## P

**Patterns synced (AdSieve)** - The Stats count of AdSieve patterns held now, with a breakdown by category. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Patterns you contributed (AdSieve)** - The Stats group that splits your submissions into Published, Sent as a variant, Counted as an upvote and Rejected. Shown only with Receive and contribute. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Probe window** - The SponsorBlock lookups made right after a YouTube video is discovered: a set number of attempts at a set interval, after the processing delay. [YouTube Feeds > How processing works](youtube-feeds.md#how-processing-works)

**Prompt caching** - Reusing a static prompt prefix across LLM calls. MinusPod requests a 5-minute cache for Anthropic system prompts and records cache reads and writes in input-token usage for every provider. Cached input on OpenAI-compatible and OpenRouter calls bills at the model's cache read rate when one is known. [LLM Providers > Prompt caching](llm-providers.md#prompt-caching)

**Parakeet** - NVIDIA Parakeet TDT 0.6B v3, the recommended local transcription backend. It runs through ONNX Runtime in the transcription helper process and is selected with `WHISPER_BACKEND=parakeet`. [Transcription > Parakeet](transcription.md#parakeet)

**Partial detection** - An episode published from pattern and cross-fetch cuts alone after the AI detection pass failed. Shows an amber badge and a Re-run detection banner on the episode page; one automatic low-priority re-detect is also queued. [How It Works > Partial Detection](how-it-works.md#partial-detection)

**Pass 1 detection (YouTube feeds)** - A per-feed switch that runs the LLM detector on a YouTube episode in addition to SponsorBlock, even when marks exist. Both sets of segments are cut. Without it, the LLM runs only on episodes with no marks, while learned patterns always run; Reprocess with AI and Re-detect ads force it for that run. [YouTube Feeds > What decides the cuts](youtube-feeds.md#what-decides-the-cuts)

**Pass-through** - One of the five presets on the per-feed Processing mode select. It turns processing off entirely: episodes are downloaded and relayed with no transcription or ad removal, though the audio may be transcoded for serving. The feed URL stays the same when you switch modes. You can still process single episodes of a pass-through feed with Reprocess, Full reprocess or Re-detect ads. [Configuration > Pass-through mode](configuration.md#pass-through-mode)

**Pass-through, per-episode** - A flag on a single episode that runs pass-through for that episode alone, even when its feed is in a different processing mode. Useful for one dynamically inserted episode that should skip ad removal while the rest of the feed keeps it.

**Pattern** - Anything MinusPod has learned from confirmed ads and reapplies to new episodes: text patterns from transcripts and audio fingerprints. Patterns catch repeat ads without spending LLM tokens. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Pattern Cleanup** - Reviews learned text patterns with an LLM and suggests trims, splits, sponsor corrections, category changes, and disabling unused or unreliable patterns. Runs can be scheduled or manual, and it has its own provider and model choice. An optional switch also fixes new patterns automatically. [Pattern Cleanup](pattern-cleanup.md)

**Podping** - An opt-in listener that watches the Hive blockchain for publish notifications and refreshes a matching feed immediately. The RPC server list is editable in settings and through the API; System Health shows the active node and checks every fallback every five minutes or on demand. Scheduled polling continues either way. [Podcasting 2.0 > Podping](podcasting-2.0.md#podping)

**Precise cut edges** - A global setting (`preciseCutEdges`) that moves each cut edge up to 1.5 seconds into the nearest pause, so no cut splits a word. Edges you confirmed, edges the reviewer locked, cue cuts and fingerprint match edges stay where they are. See also Silence snap. [Configuration > Precise cut edges](configuration.md#precise-cut-edges)

**Preparing stage** - The first stage a job shows in the status bar, before any download or transcription starts. A run that reuses a retained original, such as a local-feed reprocess or re-detect, stays in Preparing and never shows Downloading. [How It Works](how-it-works.md)

**Processing mode** - The per-feed preset, one select in Feed Settings, that decides what the pipeline does with each episode: standard, keep content only, skip ad detection, pass-through, or cue-only. Each processed episode records the mode it ran in as `processedMode`. [Episode Processing Workflows > Processing modes](workflows.md#processing-modes)

**Processing queue** - The Queue page shows active jobs and the full waiting list, with controls for queue behavior and priority. [How It Works > Processing Queue](how-it-works.md#processing-queue)

**Processing summary** - An optional paragraph ending a served episode description, with a cut line such as `3 ads removed (4:12)` and a mode line such as `Mode: Standard`. Off by default, with a per-feed override. [Podcasting 2.0 > Processing summary in episode descriptions](podcasting-2.0.md#processing-summary-in-episode-descriptions)

**Processing schedule** - An opt-in weekly window, set in Queue > Queue Control, that limits when new runs start. Outside it episodes wait in the queue and the idle local transcription model is unloaded; runs already started finish. [Configuration > Processing Schedule](configuration.md#processing-schedule)

**Processing stats** - The per-run table at the bottom of the episode page: what each run downloaded, detected, cut, held, and verified, plus elapsed stage and FFmpeg timing when available. [Web Interface > Processing stats](web-interface.md#processing-stats)

**Protect from sync** - A per-pattern switch that keeps an AdSieve pattern as it is: a sync cannot change or delete it. A protected pattern keeps matching when the matching switch is off. [AdSieve (Beta) > Your own patterns are protected](adsieve.md#your-own-patterns-are-protected)

**Provider A / Provider B** - The two LLM provider slots a pipeline stage can be routed to. The API also accepts the older `primary`/`secondary` slot values and `secondary*` settings keys. [LLM Providers > Per-Stage Providers](llm-providers.md#per-stage-providers)

**Published (AdSieve)** - The submission result for a pattern that is now in AdSieve. The server calls it created. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Publisher transcript and chapters** - The transcript and chapters a show links on its RSS item. Pass-through imports them. A Skip ad detection feed uses them instead of Whisper and the chapter model when Use publisher transcript and chapters is on. [How It Works > Skip Ad Detection](how-it-works.md#skip-ad-detection)

## Q

**Queued** - An episode with a row in the processing queue, waiting its turn. A *pending* episode is only "not yet processed"; the episode API's `jobState` field reports queued state directly. [How It Works > Processing Queue](how-it-works.md#processing-queue)

**Queue priority** - A per-feed High/Normal/Low processing-order preference, with automatic boosts for episodes published in the last 48 hours and for manual reprocesses. [Configuration > Queue priority](configuration.md#queue-priority)

## R

**Rate limit hold (AdSieve)** - The pause that holds every queued vote and submission until the time the server gives, after the AdSieve server rate limits this instance. Syncs continue. Dismissing the status bar message does not end the hold. Not the LLM Rate-limit hold. [AdSieve (Beta) > The send queue and the rate limit](adsieve.md#the-send-queue-and-the-rate-limit)

**Ready (AdSieve)** - The Check readiness result for a pattern that can be shared as it is. Ready with warnings means it can be shared and lists points, such as short text, worth a look first. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Receive and contribute (AdSieve)** - The consent choice that downloads AdSieve patterns and also votes and submits your own. It makes an instance ID, which needs secret encryption. [AdSieve (Beta) > Your choice](adsieve.md#your-choice)

**Receive patterns (AdSieve)** - The consent choice that only downloads AdSieve patterns, with no instance ID. Show lookups send a short hash prefix of the show guid. [AdSieve (Beta) > Your choice](adsieve.md#your-choice)

**Rejected (AdSieve)** - A submission result, and a Stats tile, for a pattern AdSieve refused, with the reasons shown. The Rejected by AdSieve badge stays on the pattern, and you can fix and share it again. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Relay (Culvert)** - The server MinusPod connects out to, which passes podcast app requests down that connection. The official relay is `culvert.minuspod.app`, and you can run your own by changing the Relay server setting. [Culvert > What it is](culvert.md#what-it-is)

**Remote address (Culvert)** - A feed's public address through the relay, shown next to its local address. It carries the address token, a hash in place of the show name, and the feed key, so treat it as private. Copy it with Copy remote feed. [Culvert > The remote address](culvert.md#the-remote-address)

**Remove all AdSieve patterns (AdSieve)** - The Settings action that deletes every AdSieve pattern, protected ones included, and the sync history. While receiving is on they download again at the next sync, which is a full sync. [AdSieve (Beta) > Safety](adsieve.md#safety)

**Removed by AdSieve badge (AdSieve)** - The badge on a protected or edited AdSieve pattern that the server has since removed, such as Removed: downvotes or Removed: takedown. The pattern stays with its text, and a takedown turns it off. [AdSieve (Beta) > Removals and takedowns](adsieve.md#removals-and-takedowns)

**Removed by the server since (AdSieve)** - The Stats count of AdSieve patterns you kept by protecting or editing them that the server has since removed. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Replacement sound** - The clip inserted for Remove actions, enabled by default. Turning it off omits the clip on both copy and re-encode paths; Beep actions still use the replacement clip. [Configuration > Output audio](configuration.md#output-audio)

**Reasoning budget / effort** - Controls for how much thinking an LLM does before answering. Older Anthropic models use a token budget; adaptive-only models use an effort level. [LLM Providers > Reasoning settings](llm-providers.md#reasoning-settings)

**Rate-limit hold** - An opt-in hold that puts an episode back in the queue when the LLM provider answers a 429 carrying a reset time. It stops the queue claiming any work until that time passes. Unlike the offline queue it pauses everything, Play and Reprocess included. [Configuration > Rate-Limit Hold](configuration.md#rate-limit-hold)

**Recut** - Re-cutting the retained original audio using the current ad markers, with no download, transcription, or LLM involved. It runs from **Recut now**, **Confirm and recut**, **Apply recuts** and Recut audio in the Reprocess menu. [How It Works > Reprocessing Modes](how-it-works.md#reprocessing-modes)

**Reprocess modes** - *Reprocess* (the default, learned patterns plus LLM), *Full reprocess* (LLM only, called Full Analysis in Configuration, and Reprocess with AI on a YouTube feed with an LLM), *Re-detect ads* (reuse the saved transcript), and *Recut audio*. [Configuration > Reprocessing](configuration.md#reprocessing)

**Reprocess with AI** - The name of Full reprocess (API mode `full`) on a YouTube feed with an LLM configured. It runs AI detection once even when SponsorBlock marks exist, skips learned patterns for that run, and still cuts the marks. When you start it yourself it transcribes the audio and does not use captions. [YouTube Feeds > What decides the cuts](youtube-feeds.md#what-decides-the-cuts)

**Remove cue with ad** - A cue-template option, on by default, that includes a matched ad-break cue in the cut. Programme cues remain protected. [Audio Cues > Remove cue with ad](audio-cues.md#remove-cue-with-ad)

**Resurrected** - A detection the validator rejected that the Ad Reviewer overruled and put back in the cut list. [Configuration > Ad Reviewer](configuration.md#ad-reviewer)

**Retention** - How long processed audio is kept before the episode resets to Discovered with an "Audio removed" chip. A podcast app that requests it gets it processed again. The pre-cut original can have its own shorter window, and any feed can override the whole window on its own settings page. [Configuration > Per-feed retention](configuration.md#per-feed-retention)

**Retired pattern** - A pattern disabled after an approved cleanup suggestion because it has gone unused. Its record is retained and the approval can be undone if it has not been changed afterward. [Pattern Cleanup > Suggestion kinds](pattern-cleanup.md#suggestion-kinds)

**Reviewer proposal (trimmed confirm)** - The narrower span the Ad Reviewer suggests for a held detection, kept as `reviewer_proposed_start` and `reviewer_proposed_end`. Confirming it approves only that span. The button appears only when the proposal overlaps the held span. [Configuration > Ad Reviewer](configuration.md#ad-reviewer)

## S

**Search index journal** - The `search_index_changes` table that records every change to searchable content. The search index applies it every 6 hours (refresh) and is rebuilt in full weekly. A new title or transcript can therefore take up to 6 hours to appear in search. [Web Interface](web-interface.md#search-index)

**Second scan** - See Verification pass.

**Seed sponsors** - Four toggles, one per LLM pass (detection, verification, reviewer, resurrect), that control whether that pass is handed the known-sponsor list. All on by default. [Configuration > Seed sponsors](configuration.md#seed-sponsors)

**Send queue (AdSieve)** - The persistent queue that holds votes and submissions until a background sender delivers them. It retries failures, holds everything during a server rate limit, and is rechecked against consent and the server before each send. [AdSieve (Beta) > The send queue](adsieve.md#the-send-queue-and-the-rate-limit)

**Sent as a variant (AdSieve)** - The Stats tile for submissions that were close to an existing AdSieve pattern and were added as a variant of it. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Server URL (AdSieve)** - The address of the AdSieve server, set in Settings. It must use HTTPS except for localhost, and changing it asks you to confirm and downloads the patterns again. [AdSieve (Beta) > The server URL](adsieve.md#the-server-url)

**Share (AdSieve)** - The Share to AdSieve button. In the Patterns header it opens the bulk flow and checks the patterns in the current list. On the Share tab it sends that one pattern. Nothing is sent until you confirm in the review step or press it on the Share tab. [AdSieve (Beta) > The Share button](adsieve.md#the-share-button)

**Share of pattern matches (AdSieve)** - The Stats percentage of pattern-matched ads that an AdSieve pattern matched, out of ads cut by any pattern. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Share tab (AdSieve)** - The tab in a pattern's editor that checks that one pattern, shows exactly what would be sent and the tier, and has the Share button. It appears with Receive and contribute for your own patterns and AdSieve patterns you edited. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Show lookup (AdSieve)** - A request for the show-tier patterns of one subscribed show. It is sent as a 4-character hash prefix of the show guid at each sync and when a show is added. The server calls it a hash prefix. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

**Sidecar file** - An optional file next to an archive-import audio file, sharing its exact basename. It is a `.txt` description, a `.jpg`/`.jpeg`/`.png` cover, or a `.json` file overriding title, description, publish date, season, and episode. A JSON sidecar overrides everything else, including the filename's sNNeNN token. [Local Feeds > JSON sidecar](local-feeds.md#json-sidecar)

**Segment category** - What kind of content a detected marker spans: sponsor, cross-promo, self-promo, interaction, intro, outro, or recap. Each category resolves to an action (remove, beep, keep, or mark). [How It Works > Segment Categories](how-it-works.md#segment-categories)

**Sharing tier (AdSieve)** - How widely a shared pattern reaches: show, network, ad platform or all. The readiness check names the tiers a pattern can use and the narrowest that fits, and the review step preselects the narrowest. [AdSieve (Beta) > Sharing tiers](adsieve.md#sharing-tiers)

**Short ask** - A 2 to 40 second host ask (subscribe, rate, the host's own promotion) or sponsor thank-you. The model flags it when Detect short host asks and sponsor thanks is on. It keeps its segment category and follows that category's action. [Configuration > Segment categories](configuration.md#segment-categories)

**Silence snap** - Nudging a cut boundary to the nearest silence so the edit lands between words instead of inside one. See Precise cut edges for the global setting that goes further. [Audio Cues > Silence snap](audio-cues.md#silence-snap)

**Skipped pattern (AdSieve)** - A pattern the server sent that this MinusPod cannot accept. It is counted and not retried until the server changes it or a MinusPod update changes the rules that refused it. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

**Sliding windows** - Long transcripts are fed to the LLM in overlapping chunks so nothing is missed at chunk edges; the Windows column in Processing stats counts these. [How It Works > Sliding Window Processing](how-it-works.md#sliding-window-processing)

**Source chip (AdSieve)** - The chip on every pattern that names its origin. The four are Local (you made it), Imported (you imported it), SponsorBlock (learned from SponsorBlock data, never shared to AdSieve) and AdSieve (from the server). The Source filter uses the same four. [AdSieve (Beta) > On the Patterns page](adsieve.md#on-the-patterns-page)

**Speech-free gap** - A stretch of an episode with no speech, usually music, that the transcriber found empty when it re-decoded the audio without voice detection. One beside an ad is kept by default; the setting *Cut speech-free gaps next to ads* cuts it with the ad, and each feed can override it. A gap with sign-off or resume wording still extends the ad. [Configuration > VAD Gap Detector](configuration.md#vad-gap-detector-advanced)

**Splice check** - The rule that holds a long cut for review unless the audio shows an edit point near its edges. Feeds whose ads are never joined into the audio can turn it off on their own settings page. [Configuration > Splice check](configuration.md#splice-check)

**Splice evidence** - A mark in the audio where something was joined: a transition pair, an ad-break cue, a sharp volume step, or a detected splice event. Server-inserted and edited-in ads leave these. An ad read in one take does not. [How It Works > Held for Review](how-it-works.md#held-for-review)

**sNNeNN naming token** - The `s01e01`-style prefix a local feed's archive-import files must start with to be matched: case-insensitive, zero-padded to at least 2 digits for both season and episode. Mints the episode's id and is what sidecar files are matched against. [Local Feeds > Naming scheme](local-feeds.md#naming-scheme)

**Submitted badge (AdSieve)** - The badge on a pattern you shared, Submitted or Submitted as a variant. A submitted pattern has no Share button, and the Share tab shows its state and when it was sent. [AdSieve (Beta) > On the Patterns page](adsieve.md#on-the-patterns-page)

**Sync (AdSieve)** - The background download of AdSieve patterns, daily by default or weekly, at a random time chosen once per instance. Sync now starts one at once, limited to 6 an hour. A failed sync retries after one hour, then at growing delays. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

**Sync history (AdSieve)** - The saved copies of your AdSieve patterns that MinusPod takes before a sync changes them, listed in Settings with a Restore button. [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

**Sponsor** - The advertiser behind a detection. Sponsors accumulate history per feed, which gets fed back into detection as a hint. [Web Interface > Sponsors and Normalizations](web-interface.md#sponsors-and-normalizations)

**SponsorBlock** - A community database of timestamps for sponsor reads, self-promotion, intros and similar spans in YouTube videos. On a YouTube feed its marks are the cut source by default. [YouTube Feeds > SponsorBlock categories](youtube-feeds.md#sponsorblock-categories)

**SponsorBlock state** - Where a YouTube episode is in the SponsorBlock gate: waiting, probing, watching, done, exhausted or llm. The UI shows it as one line on the episode. [YouTube Feeds > Episode states](youtube-feeds.md#episode-states)

**Staging area** - The per-feed holding folder for a local feed's uploaded archive-import batch, `<data>/import-staging/<slug>/`. Unlike the import directory, MinusPod fully manages it: it is populated by the upload endpoint and cleared out as the import commits. [Local Feeds > Bulk import](local-feeds.md#bulk-import)

**Stream follow-up** - The normal processing run queued after a stream ends, set by **Full process after a stream** (`streamFollowupEnabled`) with a per-feed override. Off keeps the streamed audio as the episode. [Configuration > Streaming JIT](configuration.md#streaming-jit)

**Stream lane** - The admission lane for stream runs. It does not wait for normal processing or its schedule, but pausing processing blocks new streams. Processing and queue rows show it as `lane: stream`. [How It Works > Streaming JIT](how-it-works.md#streaming-jit)

**Streamed** - The episode status after a stream ends, until a normal run finishes. Its page lists the ads found so far in a provisional Detected ads card. [How It Works > Streaming JIT](how-it-works.md#streaming-jit)

**Streaming** - Also called Streaming JIT. With **Stream unprocessed episodes** on, a request for an unprocessed episode gets cut audio as it becomes ready instead of an HTTP 503. Off by default; each feed can override it with `streamJitOverride`. [Configuration > Streaming JIT](configuration.md#streaming-jit)

**Subscriber feed / subscriber key** - A credential scoped to one podcast, labelled for a person or device and revocable on its own. It is a 16-character key ID, a dot and a 64-character secret. Download history labels each row with the key that fetched it, and revoking one leaves the global key and other subscribers working. [Security > Authenticated feeds](security-and-storage.md#authenticated-feeds-optional)

**System One** - A structured question protocol used by the native TypeSafe and System One-compatible providers. It supports detection, verification and ad categorization; the reviewer needs an LLM provider as of 2.103.1. Profiles are independent for each credential slot and provider type. [System One](system-one.md)

**Synthesized publish date** - The publish date MinusPod assigns a local-feed episode when none was given explicitly. Those episodes are sorted by season and episode. The newest of them anchors at import time, and earlier ones step back a day each (or space evenly between two explicit dates). [Local Feeds > Publish dates](local-feeds.md#publish-dates)

**System One Tuneables** - The Settings section for independent native-provider tuning profiles. [System One > Independent tuning profiles](system-one.md#independent-tuning-profiles)

## T

**Text pattern** - A learned chunk of ad transcript matched against new episodes by similarity. Matching is deterministic: if the same ad copy appears, it hits. See One-line pattern match for a hit on only one end of an ad. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Text recurrence hint** - An optional signal that flags transcript spans repeating near-verbatim across a show's last two or more episodes (intros, credits, boilerplate). It passes them to pass 1 detection as a hint. Off by default, and never enough alone to cut anything. [Configuration > Text recurrence hints](configuration.md#text-recurrence-hints)

**Time saved (AdSieve)** - The Stats total length of the ads cut by AdSieve patterns. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Title blacklist** - A per-feed list of case-insensitive glob patterns (e.g. `Bonus Episode *`) that skip processing for matching episode titles. A per-feed choice serves a skipped episode unmodified or hides it from the feed. Manual reprocess overrides it. [Configuration > Title blacklist](configuration.md#title-blacklist)

**Tombstone** - A deletion kept in the listening sync data with `deleted: true`, so other devices learn of it on their next sync. Clearing listening progress writes them. [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress)

**Top sponsors matched (AdSieve)** - The Stats list of the five sponsors AdSieve patterns matched most, from the log of cut ads. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Transcription fallback** - A YouTube setting that lets the configured transcription backend run for videos with no captions. Off by default, so such videos are cut from SponsorBlock marks only, or wait for marks. A global setting plus a per-feed override. [YouTube Feeds > Transcripts and chapters](youtube-feeds.md#transcripts-and-chapters)

**Transcript (VTT)** - The Podcasting 2.0 transcript MinusPod generates for the processed audio, with cut regions accounted for. [Podcasting 2.0](podcasting-2.0.md)

**Transcript differential** - Comparing the locally transcribed audio with a publisher transcript to find speech absent from the publisher's copy. Gaps need corroboration before they can be cut. [Upstream Transcript Differential](transcript-differential.md)

**Transcription backend** - The engine that turns audio into timed words: faster-whisper, Parakeet, MLX Whisper (Apple silicon Macs), or a remote OpenAI-compatible API. Chosen by `WHISPER_BACKEND` or in Settings > Transcription. [Transcription](transcription.md)

**Transcription helper** - The separate process, `python -m transcribe_helper`, that holds the local transcription model and decodes. It exits when the idle model unloads. [Transcription > The transcription helper process](transcription.md#the-transcription-helper-process)

## U

**Up next** - The queue of episodes a playback app stores on the server through listening sync. The newest whole-list change wins. [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress)

**Upvote (AdSieve)** - The vote that says an AdSieve pattern works. Confirming an ad match that came from an AdSieve pattern sends one, and so does a thumbs up on an episode that confirms it. A duplicate submission counts as one. Needs Receive and contribute. [AdSieve (Beta) > Voting](adsieve.md#voting)

**Upvotes sent (AdSieve)** - The Stats count of upvotes the server accepted. Each send counts once, so changing an upvote to a downvote adds a downvote and keeps the upvote. Downvotes sent works the same way. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Use AdSieve patterns to find ads (AdSieve)** - The Settings switch for matching. Off keeps AdSieve patterns out of text matching, audio matching and the known-sponsor hint, and labels them Not used. It takes effect on the next episode. [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

**User-Agent** - The string MinusPod sends to identify itself on an outbound request; there are two, because hosts disagree about what they will answer. [Configuration > Outbound Requests](configuration.md#outbound-requests)

## V

**Validation** - The rule-based gate every detection passes before cutting: duration limits, confidence, overlap with your corrections, cue evidence, splice checks. [How It Works > Post-Detection Validation](how-it-works.md#post-detection-validation)

**Variant (AdSieve)** - A pattern close to an existing AdSieve pattern, 75 percent or more alike, that is sent as a variant of it instead of a new pattern. An edited AdSieve pattern also goes as a variant of its original. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Verification conflict** - A second-pass finding that lands on a span the first pass deliberately kept. Your segment-action map wins, so the audio is left alone, but the finding is dropped. Only episodes processed under an earlier rule show it as a hold, under reason `verification_kept_conflict`. [How It Works > Verification Pass](how-it-works.md#verification-pass)

**Verification miss** - A standalone pass-2 detection (an ad the verification pass found but the first pass missed) that overlaps no pass-1 marker. Above a confidence floor it holds for review, or cuts automatically when autocut is enabled; below the floor it is dropped and logged rather than surfacing silently. [Configuration > Detection Tuning](configuration.md#detection-tuning)

**Verification pass (Pass 2)** - After cutting, MinusPod re-transcribes the output audio and runs detection again to catch anything the first pass missed. "Clean" means the second scan found nothing left. [How It Works > Verification Pass](how-it-works.md#verification-pass)

**Version pause (AdSieve)** - The pause on submitting and voting when the server reports an API version, its contract version, that this MinusPod does not expect. Patterns still sync, queued items wait, and they send once the versions match. [AdSieve (Beta) > The send queue and the rate limit](adsieve.md#the-send-queue-and-the-rate-limit)

## W

**Wait after a change (gPodder sync)** - The quiet time, 30 seconds by default, between the last feed change and the upload, so a bulk import is one upload. Range 0 to 600. [gPodder Sync > When it runs](gpodder-sync.md#when-it-runs)

**Waiting for review (pattern)** - The state of a newly learned pattern queued for its automatic Pattern Cleanup review, shown by a badge on the Patterns page. It is left out of text and audio matching, scope promotion and AdSieve sharing until the review has run, for at most 24 hours. [Pattern Cleanup > Fix new patterns automatically](pattern-cleanup.md#fix-new-patterns-automatically)

**Watch window** - The days after a YouTube video is published during which MinusPod keeps checking SponsorBlock, queues the episode when marks appear, and recuts it when the marks change. The watch ceiling ends it. [YouTube Feeds > How processing works](youtube-feeds.md#how-processing-works)

**Waveform Ad Editor** - The visual editor for a single detection: waveform, transcript context, and draggable boundaries, with the original audio for reference. [Web Interface > Waveform Ad Editor](web-interface.md#waveform-ad-editor)

**What to sync (AdSieve)** - The Settings choice of segment categories to keep. A change applies at the next sync, which is a full one. Unchecked categories are turned off, not deleted. [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

**Whisper (faster-whisper)** - The default local transcription backend (`WHISPER_BACKEND=local`). `WHISPER_MODEL` and `WHISPER_COMPUTE_TYPE` apply to it only. [Transcription > Whisper (faster-whisper)](transcription.md#whisper-faster-whisper)

**Webhook events** - Notifications MinusPod can send about episodes, feeds, the queue, services, and failover. Each can also go out by email. [API & Webhooks > Events](api-and-webhooks.md#events)

**Webhook template fallback** - When a custom payload template cannot render for an event, MinusPod sends a default body: a readable line for text content types, JSON otherwise. Webhook test results set `templateFallback` whether or not delivery succeeds. [API & Webhooks > Webhooks](api-and-webhooks.md#webhooks)

## Y

**YouTube feed** - A podcast feed MinusPod builds from a YouTube playlist, channel or single video. It lists the videos, downloads the audio with yt-dlp, removes sponsor segments and serves the episodes as RSS. Off by default. [YouTube Feeds](youtube-feeds.md)

**Proxy URL (YouTube)** - A YouTube setting that routes yt-dlp and YouTube Data API requests through an HTTP or SOCKS proxy. [YouTube Feeds > yt-dlp](youtube-feeds.md#yt-dlp)

**yt-dlp** - The command-line downloader MinusPod uses for YouTube. A pinned copy ships in the image, and a copy on the data volume updates daily. [YouTube Feeds > yt-dlp](youtube-feeds.md#yt-dlp)

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
