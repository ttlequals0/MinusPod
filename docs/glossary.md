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

**Adaptive refresh** - RSS checks are paced per feed based on how it publishes, between the refresh interval and a maximum wait. On by default. [Configuration > Feed Refresh and Podping](configuration.md#feed-refresh-and-podping)

**Ad chapter** - A chapter MinusPod adds for a segment it left in the audio (kept by a category action or waiting for review) so a chapter-aware player can skip it. [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters)

**Ad Review** - The Patterns page tab that lists every detection across all feeds. You can confirm or reject them in one place, and each has a play button for the flagged audio. [Web Interface > Ad Review tab](web-interface.md#ad-review-tab)

**Ad Reviewer** - A second LLM stage that double-checks each planned cut and can confirm, adjust, reject, or resurrect a detection. On by default for new installs (upgraded installs retain their setting). It requires an LLM provider; System One and TypeSafe are not supported. [Configuration > Ad Reviewer](configuration.md#ad-reviewer)

**Addressing mode** - How the LLM names an ad's position: `timestamps` (it invents start and end times) or `segment_ids` (it names numbered transcript lines that MinusPod maps to exact times). The Ad addressing mode setting is experimental, and `random` selects one per run. Each LLM-detected marker records its mode (`addressing_mode`) and the model's raw bounds (`llm_start`, `llm_end`). The stats API compares reviewer verdicts, correction rates, and snap distance per mode. [Configuration > Ad Addressing Mode](configuration.md#ad-addressing-mode)

**Ads cut by AdSieve patterns (AdSieve)** - The Stats tile counts ads that an AdSieve pattern matched and that were cut. Each cut is logged once, with the pattern's source as it was then, so a later sync or removal does not change the count. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**AdSieve (Beta)** - Shared ad patterns, called AdSieve patterns. Your instance can receive them, vote on them, and submit its own. The old bundled community set is gone. [AdSieve (Beta)](adsieve.md), [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

**AdSieve ID (AdSieve)** - The ID the server assigns to an AdSieve pattern, shown in the pattern detail dialog. The server calls it the community ID. [AdSieve (Beta) > What it is](adsieve.md#what-it-is)

**AdSieve pattern** - A pattern from the AdSieve server, as opposed to one you created or imported. It shows the AdSieve source chip, can be voted on, and can be protected from sync. [AdSieve (Beta) > What it is](adsieve.md#what-it-is)

**API token** - A long-lived `Authorization: Bearer mp_...` credential for scripts, created under Settings > Data and security > Security. It requires no CSRF header and has less authority than a session. [API & Webhooks > API tokens](api-and-webhooks.md#api-tokens)

**Archive mode** - A per-feed retention setting that retains every processed episode indefinitely, ignoring the global retention window and the Reset all episodes action. It suits shows that you never want swept, such as those that stopped publishing. [Configuration > Per-feed retention](configuration.md#per-feed-retention)

**Audio analysis** - A pre-detection pass over the audio (volume shifts, transitions, silence) whose signals feed the detector and validator. [How It Works > Audio Analysis](how-it-works.md#audio-analysis)

**Audio cue** - A short, repeated sound a show plays around its ad breaks (a sting, a jingle). MinusPod can learn one as a template and use matches as hard evidence for ad boundaries. [Audio Cue Detection](audio-cues.md)

**Audio fingerprint** - A Chromaprint signature of a known ad, stored on a pattern alongside its text. MinusPod matches it against new episodes by sound alone, with no transcript or LLM call, and measures where the ad starts and ends. It can be disabled, edited, played, or deleted per pattern. [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints)

**Audiobookshelf sync** - An option that sends new episodes to an Audiobookshelf podcast library as they finish processing. One-way, off by default. [Audiobookshelf Sync](audiobookshelf-sync.md)

**Authenticated feeds** - An optional key appended to feed URLs so only clients holding it can pull your processed feeds. [Security > Authenticated feeds](security-and-storage.md#authenticated-feeds-optional)

## C

**Cache hit rate** - The share of input tokens served from the prompt cache, computed as cache reads divided by input tokens. Shown on the Stats page for each model, run, and call; raw counts appear on hover. [Web Interface > LLM cost ledger](web-interface.md#llm-cost-ledger)

**Captions as transcript** - Uses the video's caption track as the episode transcript rather than running Whisper. Creator captions take precedence over auto-generated ones in the feed's language. A global setting and a per-feed override enable or disable it. A Reprocess with AI that you start yourself ignores captions and transcribes the audio. [YouTube Feeds > Transcripts and chapters](youtube-feeds.md#transcripts-and-chapters)

**Change feed** - The client API route, `GET /api/v1/client/events`, that lists what changed for a profile: an episode ready, a new version, a held cut, a failure, and removed audio. A client polls it with an opaque cursor. [API & Webhooks > The change feed](api-and-webhooks.md#the-change-feed)

**Chapters** - Chapter markers MinusPod preserves or generates for the processed audio, served as Podcasting 2.0 JSON and embedded in the MP3 as ID3 frames. [How It Works > Chapter Generation](how-it-works.md#chapter-generation)

**Chapter regeneration** - Refreshes an episode's chapters on demand. Each attempt receives its own processing-history entry and usage record, plus an episode log when log storage is enabled. [How It Works > Chapter Generation](how-it-works.md#chapter-generation)

**Check readiness (AdSieve)** - The check that determines whether a pattern may be shared, run by the header Share button, Export, and the Share tab. It returns Ready, Ready with warnings, or Not ready with the reasons, and the tiers the pattern can use. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns), [Configuration > What the readiness check looks at](configuration.md#what-the-readiness-check-looks-at)

**Cleanup** - The Patterns page tab for approving, rejecting, and undoing suggested edits to learned patterns. These decisions change the pattern library, not audio already published. [Pattern Cleanup](pattern-cleanup.md#approve-reject-undo)

**Confidence** - The detector's certainty (0 to 100%) that a flagged region is an ad. Only detections at or above the cut threshold are removed; the rest remain in the audio for review. [Configuration > Ad Detection Settings](configuration.md#ad-detection-settings)

**Configuration Import / Export** - Exports and restores runtime global settings and feed configuration. It preserves episodes, history, metrics, and media. [Configuration Import / Export](configuration-import-export.md)

**Contaminated pattern** - A learned ad pattern that includes show content or other material that should not be matched as an ad. Pattern Cleanup can flag it for review; nothing changes until a suggestion is approved. [Pattern Cleanup](pattern-cleanup.md#suggestion-kinds)

**Cookies file** - An optional Netscape-format `cookies.txt` from a throwaway account that yt-dlp uses for videos that require a signed-in session. It is stored on the data volume with mode 0600 and is never logged. [YouTube Feeds > Cookies](youtube-feeds.md#cookies)

**Correction** - Your verdict on a detection: "Confirm" or "Not ad". Corrections train future detection for that feed and can trigger a recut. [Web Interface > Ad Review tab](web-interface.md#ad-review-tab)

**Corroboration** - Independent evidence from another detection stage, an overlapping marker, or a matched audio cue that supports an otherwise uncertain detection, allowing it to cut rather than hold. The cross-fetch differential stage uses it to determine which candidates cut and which hold. [How It Works > Cross-Fetch Differential](how-it-works.md#cross-fetch-differential)

**Counted as an upvote (AdSieve)** - A submission result and a Stats tile for a pattern that AdSieve already had. Your copy was counted as an upvote on the existing pattern rather than creating a new one. The server calls this result duplicate. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Coverage (audio fingerprint)** - The share of a stored fingerprint found in an episode, counting only points that contain information (silence and constant tones do not count). A match requires at least the minimum coverage setting. [Configuration > Audio fingerprinting](configuration.md#audio-fingerprinting)

**Cover art badge** - The small mark MinusPod adds to a feed's artwork so you can tell the processed feed apart from the original in a podcast app. Pass-through feeds receive a grayscale version. [Configuration > Cover art badge](configuration.md#cover-art-badge)

**Cross-fetch differential** - Downloads an episode twice and compares the copies; audio that differs between fetches was inserted by an ad server, not part of the show. Runs automatically on feeds that look DAI-served. [How It Works > Cross-Fetch Differential](how-it-works.md#cross-fetch-differential)

**Cue match** - A place in an episode where a learned audio cue template was found, shown with its score and how detection used it. [Audio Cues > Cue matches on an episode](audio-cues.md#cue-matches-on-an-episode)

**Cue-only** - The experimental per-feed Processing mode that cuts from cue pairs and previously learned ad patterns, with no LLM reading the transcript. Requires an enabled ad-break-start and an enabled ad-break-end template on the feed. [Audio Cue Detection > Cue-only preset](audio-cues.md#cue-only-preset)

**Cue pair** - Two bracketing template cues, an ad-break-start and an ad-break-end, that propose an ad span without the transcript. Each cue is included in the cut unless its removal option is disabled. Experimental, off by default. [Audio Cue Detection > Ad cutting](audio-cues.md#ad-cutting)

**Culvert (feed relay)** - A Beta feature that gives a server with no inbound access a public feed address through a relay. MinusPod connects out to the relay, so no port is opened. Enabling it enables Authenticated feeds. [Culvert](culvert.md)

**Cut share limit** - The maximum share of an episode that cuts with no supporting evidence may remove together, 50 percent by default. Beyond it, those cuts are held for review rather than being cut. This prevents a wrong-language transcript or a weak model from cutting away too much of an episode. A value of 0 disables it. [Configuration > Cut share limit](configuration.md#cut-share-limit)

## D

**DAI (dynamic ad insertion)** - Ads spliced into the audio by the publisher's server at download time, so every download can have a different ad load. The same episode can run 46 minutes on one fetch and 55 on the next. [How It Works > Cross-Fetch Differential](how-it-works.md#cross-fetch-differential)

**Daily request limit** - The number of processing requests that one profile can make each day, 50 by default. A request over the limit is rejected as a whole with 429, and the count resets at midnight in the server's time zone. [API & Webhooks > Requesting processing](api-and-webhooks.md#requesting-processing)

**Defined pattern** - A user-created or AdSieve ad pattern. When its match's category resolves to Keep or Mark, the feed's Known ad patterns override determines what happens instead; by default, it cuts the match. An auto-learned pattern is not defined and follows its category's action like any detection. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Delta sync (AdSieve)** - A sync that fetches only the changes since the saved position and saves progress as pages are applied. The server calls the catalog position a change sequence. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

**Deno** - The JavaScript runtime that yt-dlp uses to solve YouTube's player challenges. Both images install a pinned, checksum-verified copy. [YouTube Feeds > Troubleshooting](youtube-feeds.md#troubleshooting)

**Device feed key** - The feed credential that a paired device receives with its device token. It is valid for every feed, fetches only feeds and their files, and is revoked when the device is removed. [Security > Device feed keys](security-and-storage.md#device-feed-keys)

**Detections Not Cut** - The episode page section listing regions the detector flagged but left in the audio: rejected by validation, below the confidence threshold, or vetoed by the reviewer. A row with a saved correction includes a Remove correction button. [How It Works > Post-Detection Validation](how-it-works.md#post-detection-validation)

**Deferred** - An episode parked because the LLM or transcription endpoint was unreachable. It retries automatically when the endpoint comes back, so the outage does not use up its retry budget. [Configuration > Offline Queue](configuration.md#offline-queue)

**Downvote (AdSieve)** - The vote on an AdSieve pattern that disables it on this instance, keeps it disabled across syncs, and prompts for a reason. Pressing the active downvote undoes it. Requires Receive and contribute. [AdSieve (Beta) > Voting](adsieve.md#voting)

**Downvote reason (AdSieve)** - The reason a downvote prompts for. The options are "It flags content that is not an ad", "Wrong sponsor", "Not an ad", "The text has other content mixed in", and "Something else". The Stats page counts them. [AdSieve (Beta) > Voting](adsieve.md#voting)

**Duplicate (AdSieve)** - A pattern whose text is 95 percent or more like one that AdSieve already has. Sharing it counts as an upvote rather than a submission. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Duration filter** - A per-feed minimum or maximum RSS duration that skips automatic and just-in-time processing outside the range. Unknown durations remain eligible; manual reprocessing overrides the filter. [Configuration > Episode duration filters](configuration.md#episode-duration-filters)

**Differential hold** - An uncorroborated cross-fetch differential candidate: the two fetches measurably differ, but no other stage, overlap, or matched audio cue supports it as an ad. [How It Works > Cross-Fetch Differential](how-it-works.md#cross-fetch-differential)

**Dormant feed** - A feed that no podcast app has fetched for the set number of days, so new episodes are no longer auto-processed until an app fetches it again. Off by default. [Configuration > Dormant feeds](configuration.md#dormant-feeds)

**Direct (processing mode)** - The per-feed preset that lists a feed's episodes and processes nothing. The served feed names the publisher's own audio, so no ad is cut, and every processing action returns 409. A paired app uses it for a show that its profile follows with the `direct` route. [Episode Processing Workflows > Processing modes](workflows.md#processing-modes)

**Download history** - The History page's Downloads tab: one row per client download of episode audio, with time, client IP, optional location, subscriber label or device, and client app. Repeat requests from one client within 15 minutes merge into one row, and rows are pruned after 90 days by default. [Download History](download-history.md)

**Download User-Agent override** - A per-feed download identifier in Feed settings > Advanced. Leaving it blank inherits the global string; cross-fetch still uses a different podcast client. [Configuration > Outbound Requests](configuration.md#outbound-requests)

**Description chapter trim** - A per-feed rule that trims a span regardless of detection. The span starts at a description timestamp line or at a chapter (published or generated) whose title matches a pattern. The span runs to the end of the episode (from the first match) or, for each match, to the next chapter. Matching generated chapters queue a recut. [Configuration > Chapter trim](configuration.md#chapter-trim)

**Dry-run import plan** - The preview a bulk archive-import scan returns before anything is written. It shows every file matched to an episode, every rejected file with a reason, and the publish date each episode would receive. Committing is rejected if any file changed since the plan. [Local Feeds > Scan, then commit](local-feeds.md#scan-then-commit)

## E

**Edited badge (AdSieve)** - The badge on an AdSieve pattern you changed. An edited pattern retains your text through syncs, and an AdSieve pattern can be shared only after you edit it, as a variant of the original. [AdSieve (Beta) > On the Patterns page](adsieve.md#on-the-patterns-page)

**Enclosure length** - The audio file size in bytes declared in an RSS item. MinusPod uses the processed file size after cutting and the publisher's declared size for unprocessed audio. [Podcasting 2.0 > Regenerated for the processed audio](podcasting-2.0.md#regenerated-for-the-processed-audio)

**Episode statuses** - *Discovered* (seen in the feed, not processed). An episode that was processed before and lost its audio to retention or Delete is also Discovered and shows an "Audio removed" chip. The other statuses are *Pending* (queued), *Processing* (running now), *Completed* (processed and in your feed), *Failed* (will retry), *Permanently failed* (out of retries), *Deferred* (waiting on an offline endpoint). [How It Works > Processing Queue](how-it-works.md#processing-queue)

## F

**Extra yt-dlp arguments** - A YouTube setting whose text is split like a shell command and added before MinusPod's own options on every yt-dlp call. Options that run programs, move files, read local files, modify the JSON output, or update the binary are rejected. [YouTube Feeds > yt-dlp](youtube-feeds.md#yt-dlp)

**Feed problems** - The System health list of feeds that have failed to refresh 3 times in a row. Each row shows a plain reason, the last success, the next retry, and a Refresh now button. [Configuration > Feed Refresh and Podping](configuration.md#feed-refresh-and-podping)

**Failover** - A standby LLM provider or transcriber that takes over a target (Provider A, Provider B, or the active transcriber). The switch happens when that target is unreachable, times out, or rejects the key, model, or billing. An automatic switch reverts after enough consecutive healthy health-probe checks; a manual one reverts on cancel. [Failover](failover.md)

**False-positive text** - Transcript text stored from a confirmed "Mark as Not Ad" correction, matched against future episodes of the same podcast to automatically suppress similar text. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Fingerprint** - An acoustic signature of a known ad, matched against new episodes without a transcript. One of the pattern types MinusPod learns from confirmed cuts. See Audio fingerprint. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Follow** - A profile's choice to keep a show in its library, with a route. Several profiles can follow one feed, and unfollowing never deletes the feed. [API & Webhooks > The library](api-and-webhooks.md#the-library)

**Force recheck all** - Starts another review of every active learned pattern, including previously reviewed ones, and replaces their pending cleanup suggestions. Work proceeds in batches. [Pattern Cleanup > Force recheck](pattern-cleanup.md#force-recheck)

**Found by audio only** - An audio fingerprint match whose marker was not contributed to by any other detection stage. The Stats page counts these. [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints)

**First pass (Pass 1)** - The main detection run over the freshly transcribed episode: patterns, cross-fetch, and the LLM reading the transcript in windows. [How It Works](how-it-works.md#how-it-works)

**Full check (gPodder sync)** - The comparison of every feed MinusPod serves with what it has pushed. It runs at a set interval, even when no changes are recorded. A value of 0 disables it. [gPodder Sync > When it runs](gpodder-sync.md#when-it-runs)

**Full sync (AdSieve)** - A sync that reads the entire catalog and removes patterns the server no longer lists. The first sync, a category, language, or server URL change, Remove all, and a stale position each cause one. A full sync skips removals that would delete more than half of your unprotected AdSieve patterns. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

## G

**Geo lookup** - An off-by-default option that sends public client IPs from download history to the ipwho.is service over HTTPS to show a city, region, and country. Private and shared-address-space IPs are never sent. [Download History > Privacy](download-history.md#privacy)

**gPodder sync** - An option that pushes the feed URLs MinusPod serves to a gPodder server (oPodSync, gpodder.net, or Podfetch) as subscriptions. Podcast apps that sync with that server then pick them up. One-way, off by default. [gPodder Sync](gpodder-sync.md)

## H

**Health probe** - A periodic check to confirm that an LLM or transcription endpoint is usable. Failover uses probe results to detect outages and recover the original provider; fresh results are shared across queued episodes. [Failover > Health probes](failover.md#health-probes)

**Held for Review** - An ad that detection wanted to cut but a guard stopped. The audio remains intact until you approve or dismiss it. For the causes, see [How It Works > Held for review](how-it-works.md#held-for-review); for the actions, see [Web Interface > Held for Review](web-interface.md#held-for-review)

**Held remainder** - The part of a larger detection that remains held for review after a portion is cut or released. It inherits the original's reviewer proposal, which is dropped or clamped when it no longer overlaps the remainder. [Web Interface > Held for Review](web-interface.md#held-for-review)

**Hide private episodes** - A YouTube setting that drops playlist entries yt-dlp cannot see (private or deleted ones) rather than listing them as undownloadable episodes. On by default, with a per-feed override; disable it when the cookies file belongs to an account that can watch them. [YouTube Feeds > Private and deleted episodes](youtube-feeds.md#private-and-deleted-episodes)

**Hold (queue)** - Any reason the queue is waiting rather than processing. A rate-limit pause stops new claims outright; an offline-queue wait parks specific episodes while the rest continue processing. The status bar indicates which one applies, and `GET /api/v1/status` returns it in a `hold` block. A closed [processing schedule](configuration.md#processing-schedule) window also holds the queue (`processingSchedule`). [Configuration > Rate-Limit Hold](configuration.md#rate-limit-hold)

## I

**Import directory** - The user-managed folder for a local feed's archive import, `<data>/import/<slug>/`. Place audio and sidecar files there. A successful commit moves the audio out and deletes that episode's sidecars. Sidecars for rejected or errored files remain for you to fix and re-scan. [Local Feeds > Bulk import](local-feeds.md#bulk-import)

**Inserted ads override** - A segment action override row: what happens to a marker whose category resolves to Keep or Mark and that overlaps a measured cross-fetch differential region. Category, Remove (Default), Beep, Mark, or Keep, applied globally and per feed. [Configuration > Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark)

## J

**Instance ID (AdSieve)** - The random private ID an instance uses to vote and submit to AdSieve. It is stored encrypted and shown on demand to a signed-in session, and the server retains only a hash of it. [AdSieve (Beta) > The instance ID](adsieve.md#the-instance-id)

**JIT blocked user agent** - An entry in Settings > Data and security > Security > Agents that skips processing. A client whose User-Agent matches is redirected to the original audio for an unprocessed episode rather than starting a run. The Download history's Block action adds `^` plus the client's first product token. [Configuration > Blocked user agents](configuration.md#blocked-user-agents-for-just-in-time-processing)

## K

**Keep action** - A per-category segment action that leaves a detected span in the audio untouched. [How It Works > Segment Categories](how-it-works.md#segment-categories)

**Known ad patterns override** - A segment action override row: what happens to a defined pattern's match when its category resolves to Keep or Mark. Category, Remove (Default), Beep, Mark, or Keep, globally and per feed. [Configuration > Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark)

## L

**Library** - The shows that one profile follows. A paired app reads it with `GET /api/v1/client/library` and changes it by following, unfollowing, or setting a route. [API & Webhooks > The library](api-and-webhooks.md#the-library)

**Library ID** - The `libraryId` returned by the listening sync route. It changes when all listening data is cleared with `DELETE /api/v1/profiles/{profileId}/listening`, so a client can tell that the server no longer holds what it sent. [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress)

**Light lane** - The admission lane for pass-through runs and standalone recuts, which need no transcription or AI call. It runs one job at a time and never waits behind or holds up a full job. [How It Works > Processing Queue](how-it-works.md#processing-queue)

**Listening sync** - The client API route through which a paired app, using its device token, stores its position, played mark, and Up next list per episode. The app also receives what other devices changed. The data is stored per profile, and MinusPod never acts on it. [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress)

**LLM fallback** - On a YouTube feed, the normal LLM pipeline runs when SponsorBlock has no marks after the last probe. On by default, with a per-feed override. [YouTube Feeds > How processing works](youtube-feeds.md#how-processing-works)

**LLM window cap** - The longest single ad the LLM may report within one detection window; longer ones are discarded. The global Longest single LLM detection setting (also the name of this cap) defaults to 7 minutes (60 to 900 s). A feed's max ad duration cap or reject override increases it for that feed. [Configuration > Longest single LLM detection](configuration.md#longest-single-llm-detection)

**Local feed** - A podcast feed MinusPod builds and serves from your own audio files, with no upstream RSS feed behind it. Episodes run through the same ad-removal pipeline. Patterns from a local feed are not shared with AdSieve. [Local Feeds](local-feeds.md)

**Long-form playlist** - The channel uploads list that a YouTube channel feed reads by default, excluding Shorts. Enable Shorts for the feed to read the full list. [YouTube Feeds > Shorts and duration filters](youtube-feeds.md#shorts-and-duration-filters)

**Low ad yield** - The amber episode badge shown when a run removed far less ad time than the feed's recent average. The run must also have removed less than 35 percent of the low end of its recent episodes. The cause is usually a lightly filled DAI download and occasionally a missed ad. [Web Interface > Processing stats](web-interface.md#processing-stats)

## M

**Matched here (AdSieve)** - The Stats count of synced AdSieve patterns that have matched on this instance since the Stats counts' start date. Its tile is labeled Matched since and that date. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**MP3 stream copy** - An opt-in cut path that preserves source-coded MP3 audio outside splice transitions and falls back to re-encoding when the cut is incompatible or fails validation. [Configuration > Output audio](configuration.md#output-audio)

**MLX Whisper** - Whisper running on the Apple GPU through the `mlx-whisper` package, available only on Apple silicon Macs. It runs in the transcription helper process and is selected with `WHISPER_BACKEND=mlx-whisper`. [Transcription > MLX Whisper](transcription.md#mlx-whisper-apple-gpu)

**Mark action** - A segment action that leaves the audio intact and publishes a skippable chapter when chapters are enabled. Keep leaves the audio intact without an ad chapter. [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters)

**Media address** - A second base URL for the episode file links in feeds, for a proxy or CDN in front of this server. Feed keys remain on the feed address unless the operator allows them to move. [Security > Media address and feed keys](security-and-storage.md#media-address-and-feed-keys)

**Media version** - The number that names one cut of an episode's audio, returned as `mediaVersion` and in the `X-MinusPod-Media-Version` header. A new number means a new cut. [API & Webhooks > Media versions](api-and-webhooks.md#media-versions-and-the-media-address)

**Not this ad (audio match)** - The button on a row in a pattern's Recent matches that sends a reject correction for that episode and marks the match. A rejected match remains in the history but no longer counts toward the pattern's matches or mean similarity. [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints)

**Multi-span Mark ad** - The selection of several transcript spans under one sponsor, each saved as a separate missed-ad correction. Each span must meet the minimum text length before saving begins. [Web Interface > Adding a New Ad](web-interface.md#adding-a-new-ad)

## N

**Neither (AdSieve)** - The consent choice that prevents this instance from contacting AdSieve. Patterns already on it continue to work. Closing the first-run prompt counts as Neither. [AdSieve (Beta) > Your choice](adsieve.md#your-choice)

**Never matched (AdSieve)** - The Stats count of synced AdSieve patterns with no match on record on this instance at any date. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Normalization** - A rule that maps sponsor name variants ("acme.com slash pod", "Acme Co") to a single sponsor so patterns and history remain tidy. [Web Interface > Sponsors and Normalizations](web-interface.md#sponsors-and-normalizations)

**Not ready (AdSieve)** - The Check readiness result for a pattern that cannot be shared, with reasons listed. The Share tab then shows no Share button. The server returns a rejection. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Not used (AdSieve)** - The label on an AdSieve pattern when Use AdSieve patterns to find ads is disabled. The pattern remains listed but is excluded from matching unless you protected it from sync. [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

## O

**Offline queue** - An opt-in hold that parks an episode when the LLM provider or Whisper endpoint is unreachable. It probes the service every few minutes and re-queues the episode once it responds. It does not stop the queue. Everything not waiting on that service continues processing. [Configuration > Offline Queue](configuration.md#offline-queue)

**One-line pattern match** - A text pattern match that finds only an ad's opening or closing line, so the span is limited to that line. When it is too short to cut, it is held as "Unverified pattern bounds" and the Ad Reviewer looks for the other end. The marker includes `pattern_open_edge` (`start` or `end`) for the end not yet placed. [How It Works > Held for Review](how-it-works.md#held-for-review)

**OPML** - A portable list of podcast subscriptions. Export all or selected feeds using their original URLs or MinusPod's ad-free URLs, then import the file into another podcast app. [Web Interface > OPML export](web-interface.md#opml-export)

**Opening window exclusion** - A global or per-feed number of seconds at the start of an episode during which ad markers are ignored. This prevents a show's opening cue from being cut as an ad. [Configuration > Detection Tuning](configuration.md#opening-window-exclusion)

**Outbound Requests** - The settings section that holds the two User-Agent strings MinusPod sends: one for audio, artwork, and chapters, and one for RSS. They are editable, so a host that starts rejecting them needs no new release. [Configuration > Outbound Requests](configuration.md#outbound-requests)

## P

**Patterns synced (AdSieve)** - The Stats count of AdSieve patterns currently held, with a breakdown by category. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Patterns you contributed (AdSieve)** - The Stats group that categorizes your submissions as Published, Sent as a variant, Counted as an upvote, and Rejected. Shown only when Receive and contribute is enabled. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Playback object** - The `playback` object that the client API returns for an episode: its `state`, file URLs, `mediaVersion`, and `pollAfter`. [API & Webhooks > The playback object](api-and-webhooks.md#the-playback-object)

**Probe window** - The SponsorBlock lookups made immediately after a YouTube video is discovered: a set number of attempts at a set interval, after the processing delay. [YouTube Feeds > How processing works](youtube-feeds.md#how-processing-works)

**Prompt caching** - The reuse of a static prompt prefix across LLM calls. MinusPod requests a 5-minute cache for Anthropic system prompts and records cache reads and writes in input-token usage for every provider. Cached input on OpenAI-compatible and OpenRouter calls bills at the model's cache read rate when one is known. [LLM Providers > Prompt caching](llm-providers.md#prompt-caching)

**Parakeet** - NVIDIA Parakeet TDT 0.6B v3, the recommended local transcription backend. It runs through ONNX Runtime in the transcription helper process and is selected with `WHISPER_BACKEND=parakeet`. [Transcription > Parakeet](transcription.md#parakeet)

**Partial detection** - An episode published using pattern and cross-fetch cuts alone after the AI detection pass failed. It displays an amber badge and a Re-run detection banner on the episode page; one automatic low-priority re-detect is also queued. [How It Works > Partial Detection](how-it-works.md#partial-detection)

**Pass 1 detection (YouTube feeds)** - A per-feed switch that runs the LLM detector on a YouTube episode alongside SponsorBlock, even when marks exist. Both sets of segments are cut. Without it, the LLM runs only on episodes with no marks, while learned patterns always run; Reprocess with AI and Re-detect ads force it for that run. [YouTube Feeds > What determines the cuts](youtube-feeds.md#what-determines-the-cuts)

**Pass-through** - One of the presets in the per-feed Processing mode select. It disables processing entirely: episodes are downloaded and relayed with no transcription or ad removal, though the audio may be transcoded for serving. The feed URL remains the same when you switch modes. You can still process individual episodes of a pass-through feed with Reprocess, Full reprocess, or Re-detect ads. [Configuration > Pass-through mode](configuration.md#pass-through-mode)

**Pass-through, per-episode** - A flag on a single episode that enables pass-through for that episode alone, even when its feed is in a different processing mode. Useful for a single dynamically inserted episode that should skip ad removal while the rest of the feed keeps it.

**Pattern** - Anything MinusPod has learned from confirmed ads and reapplies to new episodes: text patterns from transcripts and audio fingerprints. Patterns catch repeat ads without spending LLM tokens. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Pattern Cleanup** - Reviews learned text patterns with an LLM and suggests trims, splits, sponsor corrections, category changes, and disabling unused or unreliable patterns. Runs can be scheduled or manual, and it has a separate provider and model choice. An optional switch also automatically fixes new patterns. [Pattern Cleanup](pattern-cleanup.md)

**Podping** - An opt-in listener that watches the Hive blockchain for publish notifications and immediately refreshes a matching feed. The RPC server list is editable in settings and through the API; System Health shows the active node and checks every fallback every five minutes or on demand. Scheduled polling continues either way. [Podcasting 2.0 > Podping](podcasting-2.0.md#podping)

**Precise cut edges** - A global setting (`preciseCutEdges`) that moves each cut edge up to 1.5 seconds toward the nearest pause, so no cut splits a word. Confirmed edges, locked reviewer edges, cue cuts, and fingerprint match edges remain where they are. See also Silence snap. [Configuration > Precise cut edges](configuration.md#precise-cut-edges)

**Preparing stage** - The first stage a job shows in the status bar, before any download or transcription starts. A run that reuses a retained original, such as a local-feed reprocess or re-detect, remains in Preparing and never shows Downloading. [How It Works](how-it-works.md)

**Processing mode** - The per-feed preset, selected in Feed Settings, that determines what the pipeline does with each episode: standard, keep content only, skip ad detection, pass-through, direct, or cue-only. Each processed episode records the mode it ran in as `processedMode`. [Episode Processing Workflows > Processing modes](workflows.md#processing-modes)

**Processing queue** - The Queue page displays active jobs and the full waiting list, with controls for queue behavior and priority. [How It Works > Processing Queue](how-it-works.md#processing-queue)

**Processing summary** - An optional paragraph that ends a served episode description, with a cut line such as `3 ads removed (4m 12s)` and a mode line such as `Mode: Standard`. Off by default, with a per-feed override. [Podcasting 2.0 > Processing summary in episode descriptions](podcasting-2.0.md#processing-summary-in-episode-descriptions)

**Processing schedule** - An opt-in weekly window, set in Queue > Queue Control, that limits when new runs start. Outside this window, episodes wait in the queue, and the idle local transcription model is unloaded; runs already started finish. [Configuration > Processing Schedule](configuration.md#processing-schedule)

**Processing stats** - The per-run table at the bottom of the episode page: what each run downloaded, detected, cut, held, and verified, plus elapsed stage and FFmpeg timing when available. [Web Interface > Processing stats](web-interface.md#processing-stats)

**Protect from sync** - A per-pattern switch that keeps an AdSieve pattern unchanged: a sync cannot change or delete it. A protected pattern continues matching when the matching switch is off. [AdSieve (Beta) > Your own patterns are protected](adsieve.md#your-own-patterns-are-protected)

**Provider A / Provider B** - The two LLM provider slots to which a pipeline stage can be routed. The API also accepts the older `primary`/`secondary` slot values and `secondary*` settings keys. [LLM Providers > Per-Stage Providers](llm-providers.md#per-stage-providers)

**Published (AdSieve)** - The submission result for a pattern now in AdSieve. The server reports it as created. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Publisher transcript and chapters** - The transcript and chapters a show links to in its RSS item. Pass-through imports them. A Skip ad detection feed uses them rather than Whisper and the chapter model when Use publisher transcript and chapters is enabled. [How It Works > Skip Ad Detection](how-it-works.md#skip-ad-detection)

## Q

**Queued** - An episode with a row in the processing queue, waiting its turn. A *pending* episode is only "not yet processed"; the episode API's `jobState` field reports the queued state directly. [How It Works > Processing Queue](how-it-works.md#processing-queue)

**Queue priority** - A per-feed High, Normal, or Low processing-order preference, with automatic boosts for episodes published in the last 48 hours and for manual reprocesses. [Configuration > Queue priority](configuration.md#queue-priority)

## R

**Rate limit hold (AdSieve)** - The pause that holds every queued vote and submission until the time the server specifies, after the AdSieve server rate limits this instance. Syncs continue. Dismissing the status bar message does not end the hold. Not the LLM Rate-limit hold. [AdSieve (Beta) > The send queue and the rate limit](adsieve.md#the-send-queue-and-the-rate-limit)

**Ready (AdSieve)** - The Check readiness result for a pattern that can be shared as is. Ready with warnings means it can be shared and lists points, such as short text, worth a look first. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Receive and contribute (AdSieve)** - The consent choice that downloads AdSieve patterns and lets you vote on them and submit your own. It generates an instance ID that requires secret encryption. [AdSieve (Beta) > Your choice](adsieve.md#your-choice)

**Receive patterns (AdSieve)** - The consent choice that downloads only AdSieve patterns, with no instance ID. Show lookups send a short hash prefix of the show GUID. [AdSieve (Beta) > Your choice](adsieve.md#your-choice)

**Rejected (AdSieve)** - A submission result and a Stats tile for a pattern AdSieve rejected, with the reasons shown. The Rejected by AdSieve badge remains on the pattern, and you can fix and share it again. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Relay (Culvert)** - The server MinusPod connects to, which forwards podcast app requests over that connection. The official relay is `culvert.minuspod.app`, and you can run your own by changing the Relay server setting. [Culvert > What it is](culvert.md#what-it-is)

**Remote address (Culvert)** - A feed's public address through the relay, shown alongside its local address. It includes the address token (a hash in place of the show name) and the feed key, so treat it as private. Copy it with Copy remote feed. [Culvert > The remote address](culvert.md#the-remote-address)

**Remove all AdSieve patterns (AdSieve)** - The Settings action that deletes every AdSieve pattern, including protected ones, and the sync history. When receiving is enabled, they download again at the next sync, which is a full sync. [AdSieve (Beta) > Safety](adsieve.md#safety)

**Removed by AdSieve badge (AdSieve)** - The badge on a protected or edited AdSieve pattern that the server has since removed, such as Removed: downvotes or Removed: takedown. The pattern retains its text, and a takedown disables it. [AdSieve (Beta) > Removals and takedowns](adsieve.md#removals-and-takedowns)

**Removed by the server since (AdSieve)** - The Stats count of AdSieve patterns you kept by protecting or editing them that the server has since removed. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Replacement sound** - The clip inserted for Remove actions, enabled by default. Disabling it omits the clip on both copy and re-encode paths; Beep actions still use the replacement clip. [Configuration > Output audio](configuration.md#output-audio)

**Reasoning budget / effort** - Controls how much thinking an LLM does before answering. Older Anthropic models use a token budget; adaptive-only models use an effort level. [LLM Providers > Reasoning settings](llm-providers.md#reasoning-settings)

**Rate-limit hold** - An opt-in hold that returns an episode to the queue when the LLM provider responds with a 429 that includes a reset time. It prevents the queue from claiming any work until that time passes. Unlike the offline queue, it pauses everything, including Play and Reprocess. [Configuration > Rate-Limit Hold](configuration.md#rate-limit-hold)

**Recut** - Re-cuts the retained original audio using the current ad markers, with no download, transcription, or LLM involved. It runs from **Recut now**, **Confirm and recut**, **Apply recuts**, and **Recut audio** in the Reprocess menu. [How It Works > Reprocessing Modes](how-it-works.md#reprocessing-modes)

**Reprocess modes** - *Reprocess* (the default, learned patterns plus LLM), *Full reprocess* (LLM only, called Full Analysis in Configuration, and Reprocess with AI on a YouTube feed with an LLM), *Re-detect ads* (reuse the saved transcript), and *Recut audio*. [Configuration > Reprocessing](configuration.md#reprocessing)

**Reprocess with AI** - The name of Full reprocess (API mode `full`) on a YouTube feed with an LLM configured. It runs AI detection once, even when SponsorBlock marks exist, skips learned patterns for that run, and still cuts the marks. When you start it yourself, it transcribes the audio and does not use captions. [YouTube Feeds > What determines the cuts](youtube-feeds.md#what-determines-the-cuts)

**Remove cue with ad** - A cue-template option, enabled by default, that includes a matched ad-break cue in the cut. Program cues remain protected. [Audio Cues > Remove cue with ad](audio-cues.md#remove-cue-with-ad)

**Resurrected** - A detection the validator rejected that the Ad Reviewer overruled and restored to the cut list. [Configuration > Ad Reviewer](configuration.md#ad-reviewer)

**Retention** - How long processed audio is retained before the episode resets to Discovered with an "Audio removed" chip. If a podcast app requests it, it is processed again. Retention skips an episode that is in a profile's Up next, partly played, or requested and still queued. The pre-cut original can have a separate shorter window, and any feed can override the entire window on its settings page. [Configuration > Per-feed retention](configuration.md#per-feed-retention)

**Retired pattern** - A pattern disabled after an approved cleanup suggestion because it has gone unused. Its record is retained, and the approval can be undone if it has not been changed afterward. [Pattern Cleanup > Suggestion kinds](pattern-cleanup.md#suggestion-kinds)

**Reviewer proposal (trimmed confirm)** - The narrower span the Ad Reviewer suggests for a held detection, stored as `reviewer_proposed_start` and `reviewer_proposed_end`. Confirming it approves only that span. The button appears only when the proposal overlaps the held span. [Configuration > Ad Reviewer](configuration.md#ad-reviewer)

**Route (of a follow)** - Either `direct`, where the app plays the publisher's audio, or `minuspod`, where the app plays the audio that the server processes. Each profile sets the route of its own follows. A request for `minuspod` on a direct feed starts processing only if a device may add a processed show. [API & Webhooks > The library](api-and-webhooks.md#the-library)

## S

**Search index journal** - The `search_index_changes` table that records every change to searchable content. The search index applies these changes every 6 hours (refresh) and is rebuilt in full weekly. A new title or transcript can therefore take up to 6 hours to appear in search. [Web Interface](web-interface.md#search-index)

**Second scan** - See Verification pass.

**Seed sponsors** - Four toggles, one per LLM pass (detection, verification, reviewer, resurrect), that control whether that pass receives the known-sponsor list. All are enabled by default. [Configuration > Seed sponsors](configuration.md#seed-sponsors)

**Send queue (AdSieve)** - The persistent queue that holds votes and submissions until a background sender delivers them. It retries failed sends, holds everything during a server rate limit, and rechecks against consent and the server before each send. [AdSieve (Beta) > The send queue](adsieve.md#the-send-queue-and-the-rate-limit)

**Sent as a variant (AdSieve)** - The Stats tile for submissions that were close to an existing AdSieve pattern and were added as a variant of it. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Server URL (AdSieve)** - The address of the AdSieve server, set in Settings. It must use HTTPS except for localhost, and changing it prompts you to confirm and downloads the patterns again. [AdSieve (Beta) > The server URL](adsieve.md#the-server-url)

**Share (AdSieve)** - The Share to AdSieve button. In the Patterns header, it opens the bulk flow and checks the patterns in the current list. On the Share tab, it sends that one pattern. Nothing is sent until you confirm in the review step or press it on the Share tab. [AdSieve (Beta) > The Share button](adsieve.md#the-share-button)

**Share of pattern matches (AdSieve)** - The Stats percentage of pattern-matched ads that an AdSieve pattern matched, out of ads cut by any pattern. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Share tab (AdSieve)** - The tab in a pattern's editor that checks that one pattern, shows exactly what would be sent and the tier, and includes the Share button. It appears with Receive and contribute for your own patterns and AdSieve patterns you edited. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Show lookup (AdSieve)** - A request for the show-tier patterns of a subscribed show. It is sent as a 4-character hash prefix of the show's GUID at each sync and when a show is added. The server refers to it as a hash prefix. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

**Sidecar file** - An optional file alongside an archive-import audio file, sharing its exact basename. It can be a `.txt` description, a `.jpg`/`.jpeg`/`.png` cover, or a `.json` file that overrides title, description, publish date, season, and episode. A JSON sidecar overrides everything else, including the filename's sNNeNN token. [Local Feeds > JSON sidecar](local-feeds.md#json-sidecar)

**Segment category** - The type of content a detected marker spans: sponsor, cross-promo, self-promo, interaction, intro, outro, or recap. Each category maps to an action (remove, beep, keep, or mark). [How It Works > Segment Categories](how-it-works.md#segment-categories)

**Sharing tier (AdSieve)** - How widely a shared pattern reaches: show, network, ad platform, or all. The readiness check lists the tiers a pattern can use and the narrowest that fits, and the review step preselects the narrowest. [AdSieve (Beta) > Sharing tiers](adsieve.md#sharing-tiers)

**Short ask** - A 2- to 40-second host ask (subscribe, rate, or the host's own promotion) or a sponsor thank-you. The model flags it when Detect short host asks and sponsor thanks is enabled. It retains its segment category and follows that category's action. [Configuration > Segment categories](configuration.md#segment-categories)

**Show key** - The UUID that identifies a show across servers and apps. A feed that an administrator added uses its declared `podcast:guid` or, if none is declared, a key derived from its address. A feed that a device added always uses the key derived from its own address. [API & Webhooks > Show keys](api-and-webhooks.md#show-keys)

**Silence snap** - Nudges a cut boundary to the nearest silence so the edit falls between words rather than inside one. See Precise cut edges for the global setting that goes further. [Audio Cues > Silence snap](audio-cues.md#silence-snap)

**Skipped pattern (AdSieve)** - A pattern the server sent that this MinusPod cannot accept. It is counted and not retried until the server changes it or a MinusPod update changes the rules that rejected it. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

**Sliding windows** - Long transcripts are fed to the LLM in overlapping chunks so nothing is missed at chunk edges; the Windows column in Processing stats counts these. [How It Works > Sliding Window Processing](how-it-works.md#sliding-window-processing)

**Source chip (AdSieve)** - The chip on every pattern that names its origin. The four are Local (you created it), Imported (you imported it), SponsorBlock (learned from SponsorBlock data, never shared with AdSieve), and AdSieve (from the server). The Source filter uses the same four. [AdSieve (Beta) > On the Patterns page](adsieve.md#on-the-patterns-page)

**Speech-free gap** - A stretch of an episode with no speech, usually music, that the transcriber found empty when it re-decoded the audio without voice detection. One alongside an ad is kept by default; the setting *Cut speech-free gaps next to ads* cuts it with the ad, and each feed can override it. A gap with sign-off or resume wording still extends the ad. [Configuration > VAD Gap Detector](configuration.md#vad-gap-detector-advanced)

**Splice check** - The rule that holds a long cut for review unless the audio shows an edit point near its edges. Feeds whose ads are never joined into the audio can disable it on their settings page. [Configuration > Splice check](configuration.md#splice-check)

**Splice evidence** - A mark in the audio where something was joined: a transition pair, an ad-break cue, a sharp volume step, or a detected splice event. Server-inserted and edited-in ads leave these marks. An ad read in one take does not. [How It Works > Held for Review](how-it-works.md#held-for-review)

**sNNeNN naming token** - The `s01e01`-style prefix that a local feed's archive-import files must start with to be matched: case-insensitive and zero-padded to at least 2 digits for both season and episode. It mints the episode's ID and is what sidecar files are matched against. [Local Feeds > Naming scheme](local-feeds.md#naming-scheme)

**Submitted badge (AdSieve)** - The badge on a pattern you shared, either Submitted or Submitted as a variant. A submitted pattern has no Share button, and the Share tab shows its state and when it was sent. [AdSieve (Beta) > On the Patterns page](adsieve.md#on-the-patterns-page)

**Sync (AdSieve)** - The background download of AdSieve patterns, daily by default or weekly, at a random time chosen once per instance. Sync now starts one at a time, limited to 6 per hour. A failed sync retries after one hour, then at increasing delays. [AdSieve (Beta) > Receiving patterns](adsieve.md#receiving-patterns)

**Sync history (AdSieve)** - The saved copies of your AdSieve patterns that MinusPod takes before a sync changes them, listed in Settings with a Restore button. [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

**Sponsor** - The advertiser behind a detection. Sponsors accumulate history per feed, which is fed back into detection as a hint. [Web Interface > Sponsors and Normalizations](web-interface.md#sponsors-and-normalizations)

**SponsorBlock** - A community database of timestamps for sponsor reads, self-promotion, intros, and similar segments in YouTube videos. On a YouTube feed, its marks are the cut source by default. [YouTube Feeds > SponsorBlock categories](youtube-feeds.md#sponsorblock-categories)

**SponsorBlock state** - The stage of a YouTube episode in the SponsorBlock gate: waiting, probing, watching, done, exhausted, or llm. The UI shows it as a single line on the episode. [YouTube Feeds > Episode states](youtube-feeds.md#episode-states)

**Staging area** - The per-feed holding folder for a local feed's uploaded archive-import batch, `<data>/import-staging/<slug>/`. Unlike the import directory, MinusPod fully manages it: it is populated by the upload endpoint and cleared as the import commits. [Local Feeds > Bulk import](local-feeds.md#bulk-import)

**Stream follow-up** - The normal processing run queued after a stream ends, enabled by **Full process after a stream** (`streamFollowupEnabled`) with a per-feed override. Off keeps the streamed audio as the episode. [Configuration > Streaming JIT](configuration.md#streaming-jit)

**Stream lane** - The admission lane for stream runs. It does not wait for normal processing or its schedule, but pausing processing blocks new streams. Processing and queue rows show it as `lane: stream`. [How It Works > Streaming JIT](how-it-works.md#streaming-jit)

**Streamed** - The episode status after a stream ends, until a normal run finishes. Its page lists the ads found so far in a provisional Detected ads card. [How It Works > Streaming JIT](how-it-works.md#streaming-jit)

**Streaming** - Also called Streaming JIT. With **Stream unprocessed episodes** enabled, a request for an unprocessed episode receives cut audio as it becomes ready rather than returning an HTTP 503. Off by default; each feed can override it with `streamJitOverride`. [Configuration > Streaming JIT](configuration.md#streaming-jit)

**Subscriber feed / subscriber key** - A credential scoped to a single podcast, labeled for a person or device, and revocable individually. It consists of a 16-character key ID, a dot, and a 64-character secret. Download history labels each row with the key that fetched it, and revoking one leaves the global key and other subscribers working. [Security > Authenticated feeds](security-and-storage.md#authenticated-feeds-optional)

**System One** - A structured question protocol used by the native TypeSafe and System One-compatible providers. It supports detection, verification, and ad categorization; the reviewer requires an LLM provider as of 2.103.1. Profiles are independent for each credential slot and provider type. [System One](system-one.md)

**Synthesized publish date** - The publish date MinusPod assigns to a local-feed episode when none is given explicitly. Those episodes are sorted by season and episode. The newest of them anchors at import time, and earlier ones step back a day each (or space evenly between two explicit dates). [Local Feeds > Publish dates](local-feeds.md#publish-dates)

**System One Tuneables** - The Settings section for independent native-provider tuning profiles. [System One > Independent tuning profiles](system-one.md#independent-tuning-profiles)

## T

**Text pattern** - A learned chunk of ad transcript matched against new episodes by similarity. Matching is deterministic: if the same ad copy appears, it matches. See One-line pattern match for a match on only one end of an ad. [How It Works > Pattern Learning](how-it-works.md#pattern-learning)

**Text recurrence hint** - An optional signal that flags transcript spans that repeat near-verbatim across a show's last two or more episodes (intros, credits, boilerplate). It passes them to pass 1 detection as a hint. Off by default and never sufficient alone to cut anything. [Configuration > Text recurrence hints](configuration.md#text-recurrence-hints)

**Time saved (AdSieve)** - The Stats total length of ads cut by AdSieve patterns. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Title blacklist** - A per-feed list of case-insensitive glob patterns (e.g., `Bonus Episode *`) that skip processing for matching episode titles. A per-feed choice serves a skipped episode unmodified or hides it from the feed. Manual reprocess overrides it. [Configuration > Title blacklist](configuration.md#title-blacklist)

**Tombstone** - A deletion kept in the listening sync data with `deleted: true`, so other devices learn of it on their next sync. Clearing listening progress writes them. [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress)

**Top sponsors matched (AdSieve)** - The Stats list shows the five sponsors that AdSieve patterns matched most, based on the log of cut ads. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Transcription fallback** - A YouTube setting that lets the configured transcription backend run on videos with no captions. Off by default, so such videos are marked only by SponsorBlock marks, or marks are waited for. A global setting with a per-feed override. [YouTube Feeds > Transcripts and chapters](youtube-feeds.md#transcripts-and-chapters)

**Transcript (VTT)** - The Podcasting 2.0 transcript MinusPod generates for the processed audio, with cut regions accounted for. [Podcasting 2.0](podcasting-2.0.md)

**Transcript differential** - Compares the locally transcribed audio with a publisher transcript to identify speech absent from the publisher's copy. Gaps require corroboration before they can be cut. [Upstream Transcript Differential](transcript-differential.md)

**Transcription backend** - The engine that turns audio into timed words: faster-whisper, Parakeet, MLX Whisper (Apple silicon Macs), or a remote OpenAI-compatible API. Chosen via `WHISPER_BACKEND` or in Settings > Transcription. [Transcription](transcription.md)

**Transcription helper** - The separate process, `python -m transcribe_helper`, that holds the local transcription model and decodes. It exits when the idle model unloads. [Transcription > The transcription helper process](transcription.md#the-transcription-helper-process)

## U

**Up next** - The queue of episodes a playback app stores on the server via listening sync. The latest whole-list change takes precedence. Retention skips an episode in any profile's Up next. [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress)

**Upvote (AdSieve)** - The vote that indicates an AdSieve pattern works. Confirming an ad match from an AdSieve pattern sends one, and so does a thumbs-up on an episode that confirms it. A duplicate submission counts as one. Requires Receive and Contribute. [AdSieve (Beta) > Voting](adsieve.md#voting)

**Upvotes sent (AdSieve)** - The Stats count of upvotes the server accepted. Each send counts once, so changing an upvote to a downvote adds a downvote and keeps the upvote. Downvotes sent works the same way. [AdSieve (Beta) > Statistics](adsieve.md#statistics)

**Use AdSieve patterns to find ads (AdSieve)** - The Settings switch for matching. Off keeps AdSieve patterns out of text matching, audio matching, and the known-sponsor hint, and labels them Not used. It takes effect on the next episode. [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

**User-Agent** - The string MinusPod sends to identify itself in an outbound request; there are two because hosts disagree on what they will respond to. [Configuration > Outbound Requests](configuration.md#outbound-requests)

## V

**Validation** - The rule-based gate every detection must pass before cutting: duration limits, confidence, overlap with your corrections, cue evidence, and splice checks. [How It Works > Post-Detection Validation](how-it-works.md#post-detection-validation)

**Variant (AdSieve)** - A pattern that is 75 percent or more like an existing AdSieve pattern and is submitted as a variant rather than a new pattern. An edited AdSieve pattern is also submitted as a variant of its original. [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns)

**Verification conflict** - A second-pass finding that falls on a span the first pass deliberately kept. Your segment-action map takes precedence, so the audio is unchanged, but the finding is dropped. Only episodes processed under an earlier rule show it as a hold, under reason `verification_kept_conflict`. [How It Works > Verification Pass](how-it-works.md#verification-pass)

**Verification miss** - A standalone pass-2 detection (an ad the verification pass found but the first pass missed) that overlaps no pass-1 marker. Above a confidence floor, it holds for review, or cuts automatically when autocut is enabled; below the floor, it is dropped and logged rather than surfacing silently. [Configuration > Detection Tuning](configuration.md#detection-tuning)

**Verification pass (Pass 2)** - After cutting, MinusPod re-transcribes the output audio and runs detection again to catch anything the first pass missed. "Clean" means the second scan found nothing left. [How It Works > Verification Pass](how-it-works.md#verification-pass)

**Version pause (AdSieve)** - A pause on submitting and voting when the server returns an API version and its contract version that this MinusPod does not expect. Patterns still sync, queued items wait, and they send once the versions match. [AdSieve (Beta) > The send queue and the rate limit](adsieve.md#the-send-queue-and-the-rate-limit)

## W

**Wait after a change (gPodder sync)** - The quiet period, 30 seconds by default, between the last feed change and the upload, so a bulk import is a single upload. Range 0 to 600. [gPodder Sync > When it runs](gpodder-sync.md#when-it-runs)

**Waiting for review (pattern)** - The state of a newly learned pattern queued for its automatic Pattern Cleanup review, shown by a badge on the Patterns page. It is excluded from text and audio matching, scope promotion, and AdSieve sharing until the review has run, for up to 24 hours. [Pattern Cleanup > Fix new patterns automatically](pattern-cleanup.md#fix-new-patterns-automatically)

**Watch window** - The days after a YouTube video is published during which MinusPod continues to check SponsorBlock. It queues the episode when marks appear and recuts it when the marks change. The watch ceiling ends it. [YouTube Feeds > How processing works](youtube-feeds.md#how-processing-works)

**Waveform Ad Editor** - The visual editor for a single detection: waveform, transcript context, and draggable boundaries, with the original audio for reference. [Web Interface > Waveform Ad Editor](web-interface.md#waveform-ad-editor)

**What to sync (AdSieve)** - The Settings choice of segment categories to keep. A change takes effect at the next sync, which is a full sync. Unchecked categories are disabled, not deleted. [Configuration > AdSieve (Beta)](configuration.md#adsieve-beta)

**Whisper (faster-whisper)** - The default local transcription backend (`WHISPER_BACKEND=local`). `WHISPER_MODEL` and `WHISPER_COMPUTE_TYPE` apply only to it. [Transcription > Whisper (faster-whisper)](transcription.md#whisper-faster-whisper)

**Webhook events** - Notifications MinusPod can send about episodes, feeds, the queue, services, and failover. Each can also be sent by email. [API & Webhooks > Events](api-and-webhooks.md#events)

**Webhook template fallback** - When a custom payload template cannot render for an event, MinusPod sends a default body: a readable line for text content types, JSON otherwise. Webhook test results set `templateFallback` regardless of delivery success. [API & Webhooks > Webhooks](api-and-webhooks.md#webhooks)

## Y

**YouTube feed** - A podcast feed MinusPod builds from a YouTube playlist, channel, or single video. It lists the videos, downloads the audio with yt-dlp, removes sponsor segments, and serves the episodes as RSS. Off by default. [YouTube Feeds](youtube-feeds.md)

**Proxy URL (YouTube)** - A YouTube setting that routes yt-dlp and YouTube Data API requests through an HTTP or SOCKS proxy. [YouTube Feeds > yt-dlp](youtube-feeds.md#yt-dlp)

**yt-dlp** - The command-line downloader MinusPod uses for YouTube. A pinned copy is included in the image, and a copy on the data volume updates daily. [YouTube Feeds > yt-dlp](youtube-feeds.md#yt-dlp)

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
