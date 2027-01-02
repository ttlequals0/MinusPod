# Web Interface

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Overview](#overview)
- [Saving and updates](#saving-and-updates)
- [Install as an app](#install-as-an-app)
- [Dashboard views](#dashboard-views)
- [Streaming](#streaming)
- [Preferences across browsers](#preferences-across-browsers)
- [Episode rating](#episode-rating)
- [Episode actions and job state](#episode-actions-and-job-state)
- [Feed Display Title](#feed-display-title)
- [Sponsors and Normalizations](#sponsors-and-normalizations)
- [Ad Review Modes](#ad-review-modes)
- [Waveform Ad Editor](#waveform-ad-editor)
- [Adding a New Ad](#adding-a-new-ad)
- [Ad Review tab](#ad-review-tab)
- [Cleanup tab](#cleanup-tab)
- [OPML export](#opml-export)
- [Audio Cue Templates](#audio-cue-templates)
- [Held for Review](#held-for-review)
- [Partial Detection](#partial-detection)
- [Processing stats](#processing-stats)
- [LLM cost ledger](#llm-cost-ledger)
- [Search index](#search-index)
- [Filters and date ranges](#filters-and-date-ranges)
- [Screenshots](#screenshots)

A tour of the web UI. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/b9b80570-89a1-474d-971c-435e02ec5757

## Overview

The server includes a web-based management UI at `/ui/` (under the prefix when `MINUSPOD_URL_PREFIX` is set). Opening the server root redirects there:

- Dashboard with feed artwork and episode counts
- Add feeds by RSS URL with an optional episode cap
- With YouTube feeds enabled, paste a link on **Add feed** and choose **Look up**. Add a channel, playlist, or video as a feed, or save the video to [One-offs](youtube-feeds.md#one-offs).
- Settings > YouTube section (see [YouTube Feeds](youtube-feeds.md#enabling-the-feature)):
  - the **Enable YouTube feeds** switch
  - the optional Data API key (**Save key**, **Clear key**, **Test key**)
  - the processing delay, probe, and watch fields
  - the LLM fallback and captions toggles
  - the SponsorBlock private user ID (**Show**, **Copy**, **Generate**; Generate works only when no ID is stored)
  - a **Cookies** box
  - the yt-dlp status with **Update yt-dlp daily** and **Update now**
- Use the **YouTube** tab to change artwork, captions, SponsorBlock settings, and processing options. On One-offs, you can also disable channel names in titles. Episode rows show the [SponsorBlock status](youtube-feeds.md#episode-states).
- Feed management:
  - refresh, delete, and copy URLs
  - editable display title and description
  - set network override
  - per-feed episode cap
  - per-feed transcription language override
  - per-feed detection notes (free text the model sees with every episode of that show; see [Configuration > Per-feed detection notes](configuration.md#per-feed-detection-notes))
  - per-feed chapter mode (keep the show's own chapters or always generate; see [Podcasting 2.0](podcasting-2.0.md))
  - per-feed cue match threshold and cue tuning overrides
  - silence-snap and transition-snap toggles (see [Audio Cue Detection](audio-cues.md))
- Deleting a podcast stops any episode still processing; the delete confirmation indicates this when one is active.
- <a id="source-feed-url"></a>The source feed URL is shown in Feed Settings with a copy button and is editable for when a publisher moves feeds or a CDN-wrapped URL continues to fail. The server fetches and parses the new URL before saving, so a typo cannot break the feed. Existing episodes are retained (matched by GUID). The refresh log prints which URL each feed pulls from.
- Per-feed max ad duration cap: ads longer than the cap are held for review rather than cut (empty = no cap; applies on the next reprocess). The cap also raises the longest single ad the model may report for the feed; see [Longest single LLM detection](configuration.md#longest-single-llm-detection).
- Per-feed opening window exclusion: ad markers that begin within the first N seconds of an episode are ignored, so an intro cue is not cut as an ad. Values: empty = inherit the global setting, 0 = off, 1 to 600 s = this feed's window. The setting applies on the next reprocess.
- Per-feed cue-gated approval: only ads with audio-cue evidence auto-cut; others are held for review (requires cue templates).
- Require manual approval (Default: off): a Settings > Global defaults toggle alongside Only expose processed episodes. A per-feed Inherit / On / Off select alongside Hide unprocessed overrides it. Neither per-feed select is shown for local feeds, which list every episode and are never filtered by Hide unprocessed. A finished episode remains out of the served feed until you approve it; an episode still processing is not held. See [When episodes appear in the feed](feeds-and-usage.md#when-episodes-appear-in-the-feed).
- Per-feed Transcript diff select (Inherit / On / Off) under Feed Settings > Advanced, alongside Cross-fetch diff: overrides the global "Compare with the publisher transcript" default for that feed. Hidden on local feeds. See [Upstream Transcript Differential](transcript-differential.md).
- Per-feed processing mode: one select with six presets:
  - standard (Default): detect and cut ads
  - keep content only: experimental; marks show content and removes everything else; see [How It Works](how-it-works.md)
  - skip ad detection: still transcribes and builds chapters, but no ads are scanned or cut (the feed's chapter and description trim rules still apply); for ad-free shows. A Publisher assets row appears under Feed Settings > Chapters in this mode; see [How It Works > Skip Ad Detection](how-it-works.md#skip-ad-detection)
  - pass-through: relays episodes with no transcription or ad removal, though audio may be transcoded for serving. Reprocess, Full reprocess, and Re-detect ads still process the episodes you select; see [Configuration > Pass-through mode](configuration.md#pass-through-mode)
  - **Direct (list episodes, serve publisher audio)**: lists the feed's episodes and processes nothing. The served feed names the publisher's own audio, so apps play it from the publisher and no ad is cut. Available for subscribed feeds only, and not for YouTube, local, or recents feeds. On a direct feed, the page shows a note that its episodes are not processed, the reprocess, re-detect, recut, and processing actions are unavailable, and Delete remains. See [Episode Processing Workflows > Processing modes](workflows.md#processing-modes)
  - cue-only: experimental; cuts from cue pairs and previously learned ad patterns, with no LLM call. Requires one enabled ad-break-start and one enabled ad-break-end template, and exposes a per-feed safety policy and a skip-transcription toggle; see [Audio Cue Detection > Cue-only preset](audio-cues.md#cue-only-preset)
- <a id="feed-detail-tabs"></a>The feed detail page splits into tabs under the header card: Episodes (Default), Feed settings, Ad distribution, and Audio cues, plus Local audio or YouTube on those feed types. One section shows at a time, and unsaved edits survive switching tabs. The tab is retained in `?section=` (the older `#feed-settings-section`, `#ad-distribution-section`, `#audio-cues-section`, and `#feed-episodes-section` links still work). Feed Settings keeps common controls at the top. Segment actions, Cue tuning, and Advanced controls each fold into a separate card. Episode filters groups title rules and optional duration limits in a separate section.
- Episode filters: title patterns and optional RSS duration limits skip automatic and just-in-time processing. [Configuration](configuration.md#episode-duration-filters) explains visibility and manual overrides.
- Per-feed queue priority (High / Normal / Low) with automatic boosts. See [Configuration > Queue priority](configuration.md#queue-priority).
- Segment actions card on the feed settings page, with a matching global card in Settings: a four-option toggle per category (Remove, Beep, Keep, or Mark). Mark keeps the audio and publishes the segment as a chapter; see [How It Works > Segment Categories](how-it-works.md#segment-categories). Below the categories, under Overrides, the Known ad patterns and Inserted ads rows (Category, Remove, Beep, Mark, or Keep) determine what happens to those markers. They apply when their category is set to Keep or Mark. See [Configuration > Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark). On the feed page, each row adds Inherit, and on a phone its six choices sit in a 3 by 2 grid.
- Ad chapters block (Settings > Transcripts and chapters): chapter and resume titles, minimum confidence, and include-held. The block also has a helper line that links to Segment actions, where setting a category to Mark is what chapters it. See [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters).
- Per-feed retention override: inherit the global window, keep for N days, or archive. See [Configuration > Per-feed retention](configuration.md#per-feed-retention).
- Per-feed original audio override on the same page: inherit, keep, or discard the uncut copy; see [Configuration > Per-feed retention](configuration.md#per-feed-retention)
- Per-feed stat cards above Feed Settings: episode counts by status (colored to match the status badges) plus episodes processed, ads removed, time saved, and LLM cost
- Feed cards, list rows, and the feed page show how many profiles follow the feed, for example "2 followers", or "No followers". On the dashboard, the followers filter offers **All feeds** and **No followers**, which lists only feeds that nobody follows. The filter is retained in the address as `followers=none`.
- Dashboard feeds show compact per-status counts (for example, "10 Disc / 2 Pend / 4 Comp") so feed health is visible without clicking in
- Ad Distribution panel on the feed detail page: a histogram of where ads have historically been cut across the feed, with learned prior zones marked
- Feed page artwork links to the show's website in a new tab when the feed declares one
- Episode discovery: all episodes surface on refresh, and any episode can be processed from the feed detail page
- <a id="bulk-actions"></a>Bulk actions: select multiple episodes to process, reprocess, run a full analysis, re-detect ads on the existing transcript, delete, or set or clear pass-through. The per-episode Recut Audio mode is not a bulk action.
- The episode list marks an episode that a feed filter rule matches with a Filtered chip, and its tooltip names the matching rule.
- Pass-through can also be set or cleared for a single episode from its detail page (in the Reprocess menu). A pass-through episode skips transcription and ad removal, and its audio may be transcoded for serving. A Pass-through chip on the episode header and in the episode list marks an episode processed in pass-through. That covers an episode set to pass-through, one from a pass-through feed, and a YouTube episode relayed as published. Chapters and a transcript published upstream are imported and shown, with a Publisher transcript badge; episodes already in pass-through pick them up on their next reprocess. The per-episode control is disabled when the entire feed already runs in pass-through mode.
- Live title search filters the full feed as you type, including episodes outside the current page. Search is case-insensitive and treats wildcard characters literally.
- List pages keep their page number, sort, and filters in the URL: the dashboard feeds list, feed pages, Processing history, Downloads, Sponsors, Patterns, Detected ads, Ad review, and the Queue. Back and reload return to the same view. The address contains only filter values, sort keys, and page numbers, with defaults omitted.
- Select all on page selects the visible rows. Select all matching episodes spans every page and skips queued or running episodes. Bulk actions accept at most 500 episodes; larger selections show a message and disable the actions.
- The status filter's **Filtered** option lists the episodes a feed filter rule matches, the same episodes that show the Filtered chip. **All statuses** still lists every episode. The option replaces the other status choices rather than combining with them.
- Sort by publish date, episode number, or creation date; paginated (25, 50, 100, or 500 episodes per page). Changing search, status, or sort clears the selection.
- AdSieve (Beta): a first-run prompt asks what the instance should do (Receive patterns, Receive and contribute, or Neither) and sends nothing before the answer.
  - Settings > AdSieve contains the choice, server URL, sync schedule and Sync now, categories, and instance ID. The section also contains sync history with Restore, the Use AdSieve patterns to find ads switch, and Remove all.
  - The Patterns page shows a source chip, state badges, vote buttons, and Protect from sync on each AdSieve pattern, with a Source filter. A Share to AdSieve button in its header checks your patterns and submits them in bulk. The pattern editor's Share tab checks and submits one pattern. Both use the same readiness rules, review, and send queue.
  - The Stats page has an AdSieve section. System health has an expandable AdSieve row.
  - When AdSieve rate limits the instance, a Retry now button alongside the message in the status bar, Settings, System health, and the export review step ends the hold early.

  See [AdSieve (Beta)](adsieve.md).
- Pattern management: view and manage cross-episode ad patterns with sponsor names. The detail modal edits a pattern's sponsor, text template, active state, and segment category. Pattern management also includes an Ad Review tab for triaging detections across all podcasts. A pattern that is waiting for its automatic Pattern Cleanup review shows a "Waiting for review" badge on its card, table row, and detail dialog. Pattern cards keep the same lines at the same height whether or not they have a state badge.
- <a id="apply-recuts"></a>Review decisions are recorded as you make them, then applied together. The Ad Review and Detected Ads pages show an Apply recuts button that recuts each waiting episode once, however many decisions it collected. A feed's page has the same button for only that feed's episodes.
- Segment category is editable in place: on an Ad Review or Detected Ads row, in the Detected ad window, and per pattern in the Ad Patterns table. The segment category determines whether a span is cut, beeped, or left in.
- Episode page marker badges: a segment left in by Keep shows "Kept"; one left in by Mark shows "Marked" instead, in the header and in the kept-segments list.
- Sponsor management: view, add, edit, and remove sponsors, each with its linked-pattern count, created date, and last-matched date
- <a id="processing-history"></a>Processing history with stats, filtering by podcast, and CSV or JSON export; failed runs show their error reason under the episode title, with the full text on hover.
- <a id="stats-dashboard"></a>Stats dashboard with charts: avg, min, and max metrics, top podcasts by ads, episodes by day, token usage, and a sortable podcast table. The dashboard also has an addressing-modes card that compares contract compliance and ad yield per mode (see [Configuration > Ad Addressing Mode](configuration.md#ad-addressing-mode)).
- JSON schema response format (Settings > AI and transcription > LLM provider; Default: off): opt-in for OpenAI-compatible endpoints, probed per model. The format falls back to plain JSON mode where it is not supported. The format is also opt-in for Ollama (see [Configuration](configuration.md#json-schema-response-format)).
- <a id="settings-categories"></a>Settings are grouped into six categories: **General**, **AI and transcription**, **Detection**, **Output**, **Data and security**, and **Device management**. System status and Search settings remain above them. Wide screens show a category sidebar and narrower ones a category bar.
- Settings for LLM provider, AI models, ad detection prompts, retention, system stats, token usage, and cost. Each customizable prompt has a separate Reset button; see [Configuration > Ad Detection Settings](configuration.md#ad-detection-settings).
- <a id="date-and-time"></a>Date and time (Settings > General > Date and time): **Date format** (Automatic (browser), MM/DD/YYYY, DD/MM/YYYY, or YYYY-MM-DD) and **Time format** (Automatic, 12-hour, or 24-hour). **First day of week** (Automatic, Sunday, Monday, Saturday, or Friday) sets the week start in the stats charts. Each select saves on change for every browser. Times always use the browser's time zone. API: `dateFormat`, `timeFormat`, and `weekStart` on `PUT /api/v1/settings/ad-detection`.
- <a id="whats-new-dialog"></a>What's new dialog (Settings > System status): after the app version changes, or on a browser's first load, each browser opens a dialog. Once it is closed, that browser does not see it again for that version. It lists the changelog sections newer than the version that browser last saw, with links to the GitHub repository and release notes. A browser with no recorded version shows the running version's section only. The **Show what's new after an upgrade** toggle (Default: on) disables the automatic dialog, first load included. A browser that blocks site storage cannot record the version and sees the dialog on every load. The Version entry on Settings reopens it with the latest ten sections. The text comes from the `CHANGELOG.md` bundled in the image, served by `GET /api/v1/changelog`.
- <a id="update-checks"></a>Update checks (Settings > System status, below System health): shows the running version and channel and whether a newer release exists. **Update settings** contains the **Channel** select (Default: Stable), the **Check for updates daily** switch (Default: on), and a **Check for updates** button. Stable is the latest full release; Edge is the latest release of any kind, pre-releases included. With the daily switch on, a newer release on the selected channel fires the `Update Available` webhook event once per version; the button only refreshes the display. See [API and Webhooks > Events](api-and-webhooks.md#events). API: `GET/PUT /api/v1/settings/update-check`.
- Database backups (Settings > Data and security): encrypted downloads and scheduled plain SQLite snapshots with a Back up now button. See [Configuration > Scheduled Database Backups](configuration.md#scheduled-database-backups).
- <a id="culvert"></a>Culvert (feed relay) (Settings > Data and security; Beta; Default: off): the **Use Culvert** switch, the connection state, the relay server, and **Reset address** and **Rotate secret**. When it is enabled, each feed's copy button offers local and remote addresses. See [Culvert](culvert.md).
- <a id="device-management"></a>Device management (Settings > Device management): a category with four sections, each collapsed by default and loaded only when opened. **Profiles** (`#device-profiles`) covers profiles, paired devices, pairing, and requests used. **Server** (`#device-server`) contains the server name and the address list. **Limits** (`#device-limits`) contains the limit fields. **Episodes in use** (`#device-episodes-in-use`) contains the cleanup protection switch and its number of days. A link to `#device-management` opens the category and the Profiles section. See [API and Webhooks > Client API](api-and-webhooks.md#client-api).
  - Each profile row shows the requests it made today, for example "12 of 50 requests today". The row's actions menu has **Reset today's requests**. It asks for confirmation, sets the count to 0, and the profile can request processing again immediately. The action is disabled when the count is 0.
  - The **Limits** section has eleven fields:
    - Profiles per server
    - Devices per profile
    - Pairing code lifetime (minutes)
    - Incorrect PINs before a code is void
    - Sync items per profile
    - Stored item size per profile (bytes)
    - Statistics rows per profile
    - Change history retention (days)
    - Requests per profile per day
    - Latest episodes per request
    - New feeds per profile per day
  - **Save limits** saves them together. Lowering a limit does not remove existing profiles or devices.
  - **Requests per profile per day** (1 to 1000, Default: 50) is the daily request limit. The day resets at midnight in the server's time zone. **Latest episodes per request** (1 to 50, Default: 10) caps `latest` in a prepare request. **New feeds per profile per day** (1 to 500, Default: 50) is the daily limit of feeds that a paired device can add to the server. A library match at pairing first uses a lifetime allowance of 500 new feeds for each profile, outside this limit. See [API and Webhooks > The daily limit of new feeds](api-and-webhooks.md#the-daily-limit-of-new-feeds).
- <a id="media-address"></a>Media address (Settings > Authenticated feeds, below the feed address): a second address for episode files, for a proxy or CDN in front of this server. Leave it empty to keep files on the feed address. **Save media address** saves it, and **Test media address** fetches one public file through both addresses and compares status, type, and length. The field is read-only when `MEDIA_BASE_URL` is set.
  - **Send feed keys to the media address** (Default: off) lets links that contain a feed key use the media address. Turning it on asks for confirmation because the media host then receives every feed key in the links it serves. Saving a different host with keys on asks again, and **Save with keys off** saves the address without them. Changing the host turns the switch off.
  - A feed's **Media address** row (Feed Settings, with the choices Use global, On, and Off) overrides the address for that feed's episode files. Off retains them on the feed address.
- <a id="database-stats"></a>Database stats (Settings > Data and security): SQLite journal mode, busy timeout, database and WAL sizes, free pages, slow statements, long transactions, and longest commit. The section also has a **Run passive checkpoint** button. Counters cover the responding worker process and reset when it restarts. See [Deployment > SQLite diagnostics](DEPLOYMENT.md#sqlite-diagnostics).
- <a id="reset-all-episodes"></a>Reset all episodes (Settings > Data and security > Data management): the deleted files cannot be recovered. It applies to every processed, failed, or permanently failed episode that has a processed file. It deletes the processed audio, the retained pre-cut original, waveform data, chapter images, and the saved transcript, ad markers, and chapters. The episode returns to discovered with its ad counts zeroed. Episode rows, feeds, processing history, patterns, sponsors, and settings are retained, and a podcast app request (where just-in-time processing is allowed) or Reprocess processes the episode again. Retention windows are ignored. Local feeds and feeds set to Archive are skipped. Limited to once per hour. The per-feed retention help calls it Clear all processed audio. API: `POST /api/v1/system/cleanup`.
- Clear profile listening data (Settings > Data and security > Data management): asks for a profile, then clears that profile's playback positions, Up next items, statistics, and shared items. The profile's paired apps learn of this on their next sync. API: `DELETE /api/v1/profiles/{profileId}/listening`.
- Clear web player positions (Settings > Data and security > Data management): removes the resume positions that the web player saved in this browser. It changes nothing on the server. See [API & Webhooks > Listening progress](api-and-webhooks.md#listening-progress).
- <a id="diagnostic-export"></a>Troubleshooting (Settings > Data and security > Troubleshooting): a Configuration export card (redacted settings and feed configuration as JSON). The section also has a Diagnostic export card covering the last 1, 6, or 24 hours. The diagnostic export contains event times and source locations plus, for warnings and errors, the message template and exception type; logged values are omitted from those events. The events list only failed or slow API requests (with route template, method, status, and duration), while a per-route summary counts all of them. It contains a system summary (version, operating system, runtime, transcription backend), a setup summary of on/off flags with no URLs or keys. The export also contains the processing runs in the window with status, timings, and ad counts but no feed or episode names. It also lists episodes rated in the window (up to 500) with slug, episode ID, title, rating, rating time, marker counts, and any free-text notes you wrote. See [API and Webhooks](api-and-webhooks.md).
- Offline queue (Queue > Queue Control): hold episodes when a self-hosted LLM or Whisper endpoint is down. See [Configuration > Offline Queue](configuration.md#offline-queue).
- Whisper pool (Settings > Transcription): process several episodes at once on a remote Whisper backend. See [Configuration > Whisper Pool](configuration.md#whisper-pool).
- Parallel decode workers (Settings > Transcription): how many Parakeet windows decode at once on CPU (1 to 16, Default: 1). The setting shows a hint when the backend or device means it has no effect. See [Transcription](transcription.md).
- Device, Concurrent GPU decodes, Tail re-run minimum and maximum, and Verification pass by default (Settings > Transcription):
  - device for the local backends (auto, CPU, or GPU)
  - how many local transcriptions decode on the GPU at once
  - the tail length range that is transcribed again without voice-activity filtering
  - whether verification re-transcribes the processed audio
  - A link in the section goes to the standby transcriber in Failover. See [Transcription](transcription.md).
- Rate-limit hold (Queue > Queue Control): pause the queue when the LLM provider reports a 429 with a reset time. See [Configuration > Rate-Limit Hold](configuration.md#rate-limit-hold).
- Processing schedule (Queue > Queue Control): start new runs only within a weekly window, for example, overnight on a shared GPU. See [Configuration > Processing Schedule](configuration.md#processing-schedule).
- <a id="queue-page"></a>Queue page: active jobs show progress and cancellation controls. The full waiting list is paginated, shown as a table from 1280 px and as cards below that. Each row has links and -/+ buttons that raise or lower its priority. Pass-through runs and standalone recuts run in a light lane alongside the main job, so a row further down the list can start before the rows ahead of it. A standalone recut is not held by a provider rate-limit hold. A row that the scheduler will not yet admit explains why: the blocked phase, the account slot, the reason, and when the block lifts. A cancel takes effect once the model request in flight returns or times out; the rest of that step does not run.
- Queue page tabs: **Queue** contains the content above. **Episode review** (`?tab=review`) lists the episodes that need you, as a table from 1280 px and cards below. Its Awaiting approval section has a checkbox per episode, Select all, and Approve selected (n). Each row in that section shows the feed, how long the episode has waited, and its ad and held counts. Its Held detections section lists episodes with held ads and links to them on the episode page's Ads tab.
- Provider account switch (Settings > AI and transcription > LLM provider): changing a slot's endpoint or provider type lists the runs still bound to the current account before you save. The change also asks whether to requeue those runs on the new account (Default) or cancel them. In-flight work is never moved silently.
- Failover (Settings > AI and transcription): standby LLM provider and transcriber with a status row per target and manual Trigger, Cancel, and Probe now controls. See [Failover](failover.md).
- Reasoning fallback level: it sits in Settings > AI and transcription > LLM tunables, under the per-stage reasoning effort controls. When a model uses its entire output budget on reasoning, the retry runs with less reasoning. Automatic disables reasoning for the Ollama provider and tries low effort first elsewhere; select Low effort first or Reasoning off to force one. It saves with Save LLM tunables, and Reset returns it to Automatic.
- Pattern Cleanup (Settings > Detection > Pattern cleanup): scheduled LLM review of learned patterns, reviewed on the Patterns page's Cleanup tab (Default: off). An optional Fix new patterns automatically switch applies a split or a text-only trim to a newly learned pattern without approval. See [Pattern Cleanup](pattern-cleanup.md).
- A status bar shows processing progress across all pages. It also appears when the queue holds work with nothing running. It names the provider reset time for a rate-limit pause, the unavailable service for an offline wait, the time the processing schedule window opens, or the targets on failover. See [How It Works > Real-Time Processing Status](how-it-works.md#real-time-processing-status).
- <a id="system-health"></a>System health panel (Settings > System status): an overall Healthy, Warning, or Critical badge, then rows for Transcriber, Podping (with Check now), Feed refresh, Failover, AdSieve, and LLM provider. The LLM provider row shows the provider and model, whether the last call succeeded, and the circuit breaker. An Ad reviewer line under it indicates when enabling the reviewer is recommended. The line is read from what the app already recorded and makes no separate call. A Feed problems list has a Refresh now button per feed. The badge is Critical when the transcriber is unavailable or the Podping listener is enabled and every node is down. It is Warning for a degraded feed refresh, a partly down Podping listener, a failed last transcription or LLM call, an open LLM circuit breaker, or any target on failover. Failover also turns its row to warning. The AdSieve row is not part of the badge.
- Outbound Requests (Settings > Data and security): the User-Agent strings MinusPod sends when it fetches feeds, audio, and artwork, plus a toggle for URL query strings in download logs. See [Configuration > Outbound Requests](configuration.md#outbound-requests).
- OPML export with original or ad-free (modified) feed URLs
- Optional cover-art badge that marks the filtered feed (Settings > Output > Cover art), with a Refresh all artwork button. Pass-through feeds receive a grayscale badge with a white ring.
- Global defaults section in Settings: Auto-Process, the auto-process window, Pause auto-process for unrequested feeds ([Dormant feeds](configuration.md#dormant-feeds)), Max Feed Episodes, Only Expose Processed, verification, and cross-fetch differential. Each feed can inherit or override them; see [Configuration > Global feed defaults](configuration.md#global-feed-defaults).
- Chapter mode default in Settings > Transcripts and chapters, with the same per-feed inheritance
- Episode description toggles in Settings > Output > Transcripts and chapters: List chapters in episode descriptions, Add a processing summary to episode descriptions, and Add review links to episode descriptions. Each feed overrides them with Inherit / On / Off rows in Feed Settings > Chapters (Chapter list, Processing summary, Review links). See [Podcasting 2.0 > Processing summary in episode descriptions](podcasting-2.0.md#processing-summary-in-episode-descriptions).
- Use publisher transcript and chapters (Settings > Output > Transcripts and chapters): takes the publisher's timed transcript and chapters rather than Whisper and the chapter model. The per-feed Publisher assets row shows only in Skip ad detection mode.
- Cut speech-free gaps next to ads (Default: off) in Settings > Detection > Ad detection: when a stretch with no speech, usually music, touches an ad, the toggle cuts it with the ad. Each feed overrides it with the Speech-free gaps select (Use global setting (Default), Cut, or Keep) under Feed settings > Advanced. See [Configuration > VAD Gap Detector](configuration.md#vad-gap-detector-advanced).
- Cut share limit (% of episode) in Settings > Detection > Ad detection: holds a large share of unsupported cuts for review (Default: 50 %); 0 disables it. See [Configuration > Cut share limit](configuration.md#cut-share-limit).
- Queue priority boosts in Queue > Queue Control; see [Configuration > Queue priority](configuration.md#queue-priority).
- Notifications for processed episodes, permanent failures, auth failures, exhausted spend limits, structural rate-limit hits, and episodes awaiting approval or holding detections for review. Notifications are delivered by webhooks or native email (Settings > Data and security > Notifications). See [API and Webhooks > Events](api-and-webhooks.md#events).
- Podcast search from Add feed, using Apple's iTunes directory (Default) or Podcast Index when configured
- Search: press Ctrl+K on Windows or Linux, or Cmd+K on macOS to open the keyboard palette, or use the search field on the Dashboard. Both return shows, episodes, and transcript matches together, spanning every episode status. The header magnifier, or the palette's "Advanced search" link, opens a dedicated search page with type filters plus pattern and sponsor matches.
- 32 themes (Catppuccin, Dracula, Nord, Gruvbox, Solarized, Tokyo Night, Rose Pine, Kanagawa, Ayu, One Dark, Everforest, Night Owl, Monokai, and more) with a light/dark toggle. Ayu (Default) applies until you select another; see the theme sheet under Screenshots.
- Installs as an app on phones, tablets, and desktops ([Install as an app](#install-as-an-app))

### Saving and updates

Settings shows whether a control uses the page's Save Changes button, its own Save button, or an immediate action. Unsaved drafts prompt before navigation or closing an editor. Cancel retains the draft; Discard closes it without saving. Browser reload or close uses the browser's own prompt.

A round **Back to top** button appears at the bottom right of every page after you scroll about one and a half screens down. It sits above the phone tab bar and the Settings save bar, hides when a dialog is open, and moves keyboard focus to the page heading.

When an app update is ready, a banner offers Reload. Finish saving or discard drafts before applying it. Updates never reload the page automatically when a draft is open.

Feed deletion, settings reset, and replacement imports use explicit confirmation dialogs that name the target and consequences. Failed requests show an error and Retry where supported; a failure does not mean an empty list.

### Install as an app

The web UI is a Progressive Web App. When installed, it opens full screen from its own icon with no browser toolbar and retains your login session. Browsers offer to install only over HTTPS, so put the server behind the reverse proxy or tunnel from the [installation guide](installation.md) first.

| Platform | How |
|---|---|
| iPhone and iPad | Open the UI in Safari, tap Share, then Add to Home Screen. Only Safari can install it on iOS. Chrome and Firefox there cannot. |
| Android | Chrome offers an Install prompt on first visit. If it does not, open the browser menu and choose Install app or Add to Home screen. |
| macOS | Chrome and Edge show an install icon at the right end of the address bar. Safari 17 and later: File, then Add to Dock. |
| Windows | Chrome and Edge show the same install icon in the address bar, or use the browser menu and choose Install MinusPod. |

The installed app updates the same way as the browser tab: when a new version is ready, the Reload banner appears and applies it. To remove it, delete the icon as you would any app.

### Foldable phones

The layout pads the page and its fixed bars by the left and right safe-area insets, so content remains clear of the side bar on a folded outer display. Summary grids keep even column counts at tablet-like widths so cards divide cleanly at a center fold. On a two-segment viewport, such as a partly folded device, dialogs remain within one half rather than crossing the hinge.

### Dashboard views

The dashboard toolbar has a Podcasts / Episodes switch (an icon menu on mobile).

- **Podcasts** is the original view, one card or row per show, with the grid and list layouts and the sort control.
- **Episodes** is organized around recent work: one section per podcast with its cover, title, total episode count, a "View all episodes" link, and that show's latest episodes.

The View menu sets how many episodes each podcast section shows, from 1 to 10 (Default: 3). The browser remembers the chosen view and count.

Episode rows show the same status and actions as the feed page. On YouTube feeds with an LLM configured, **Full Analysis** appears as **Reprocess with AI**. **Re-detect ads** requires a saved Whisper transcript.

- On One-offs, **Delete** removes the episode and its files.
- On other feeds, **Delete** removes downloaded audio and retains the episode history and any uploaded original. An **Audio removed** label marks episodes that need processing again.
- Recents remains out of the grouped view because its episodes already appear under their own shows.

The dashboard fetches one page of feeds at a time, sorted on the server before the page is cut. Changing the sort returns you to page one. Only the active view is fetched. Screens that require every feed, such as the podcast pickers on Stats, History, and Patterns, retain a separate unpaginated request.

### OPML export

Use **Export OPML** on the dashboard to download all or selected subscriptions
with MinusPod's ad-free feed URLs. The picker starts with every feed selected;
use Select all or individual checkboxes to change the selection. Exports use
custom feed names when set. If the feed list cannot load, Retry fetches it again.

Settings > Data and security > Data management also offers full exports with either original or
modified URLs. Original URLs point to the publishers; modified URLs point to
MinusPod and include the feed key when authenticated feeds are enabled.

When [Culvert](culvert.md) is enabled, both places have an address choice: **Local addresses** or **Remote addresses (Culvert)**. Remote addresses apply to modified URLs only and are saved as `minuspod-feeds-remote.opml`.

API clients can use `GET /api/v1/feeds/export-opml?mode=modified` for all feeds,
or `POST` to the same URL with `{"slugs":["example-podcast"]}` for a selection.
The POST form avoids URL-length limits for large selections. See
[API & Webhooks](api-and-webhooks.md#api).

### Episode player

A completed episode plays in a built-in player rather than the browser's native controls.

- With chapters, a row above the scrubber shows the current chapter title with previous and next buttons. Previous restarts the current chapter when you are more than 3 seconds into it; otherwise, it jumps to the chapter before.
- The scrubber marks chapter starts and shows elapsed and remaining time.
- Below it: skip back 15 seconds, play and pause, skip forward 30 seconds, and a speed button that cycles 1x, 1.25x, 1.5x, 1.75x, 2x, and 0.8x. The speed is remembered per browser.
- With focus on the player, Space plays or pauses, Left Arrow skips back 15 seconds, and Right Arrow skips forward 30 seconds.
- The episode description and chapter notes sit under the player, collapsed with a Show more button when long.
- Playback resumes from the position that the player saved in this browser. The web player does not sync: it neither reads nor writes the [listening progress](api-and-webhooks.md#listening-progress) that paired apps use. It saves the position every 30 seconds while playing, on pause, and on leaving the page, and marks the episode played at the end. An episode within 30 seconds of its end starts from the beginning.
- A completed episode shows a **Played** badge.
- When playback resumes from a position saved in this browser, a notice gives the resume time and a **Start over** button that returns to the start. If the episode has been cut again since the position was saved, the notice adds that it resumed from an earlier cut.

### Streaming

With streaming enabled, a podcast app that requests an unprocessed episode receives cut audio as it becomes ready rather than an HTTP 503. The settings and limits are in [Configuration > Streaming JIT](configuration.md#streaming-jit).

- Settings > Streaming has the **Stream unprocessed episodes** switch, **Full process after a stream**, **Concurrent streams**, **Listeners per worker**, **Stream bitrate**, **First chunk length**, and **Chunk length**. Another switch, **Show the stream player on the episode page**, shows or hides the stream player there.
- Feed Settings > **Streaming** overrides the switch for one feed (inherit, on, or off). The **Full process after a stream** override in the same panel sets whether a normal run follows a finished stream for that feed.
- A streamed episode has the status **Streamed** until a normal run finishes. Its page lists the ads found so far in a provisional **Detected ads** card, and corrections open after the full run.
- The Queue page has a **Streaming** tab, and a **Stream** tag marks stream runs in the processing list.
- History marks stream runs and excludes them from the averages.

### Preferences across browsers

Theme, playback speed, transcript view, dashboard layout, and dismissed notices are stored on the server, so they follow you to another browser. Choices already saved in a browser are uploaded once if the server has none. **Use full width beside a side cutout** remains on the device. API: `GET` and `PUT /api/v1/settings/preferences`. See [API & Webhooks](api-and-webhooks.md#api).

### Episode rating

Rate how well MinusPod handled an episode with **Thumbs up** or **Thumbs down** on the episode page, then press Save.

- **Thumbs down** is feedback only, with an optional comment of up to 2000 characters. It changes no markers, the audio is unchanged, and no recut is queued.
- **Thumbs up** clears any comment and records a confirm correction for every cut ad marker except community marks. That is the same as pressing Confirm on each marker, including pattern learning and the upvote on a matched AdSieve pattern. The rating saves immediately; audio fingerprints for the confirmed ads are built shortly after in the background. The next reprocess force-accepts those spans.
- A thumbs up also dismisses any ads still held for review, like pressing Dismiss on each. Nothing is recorded for pattern learning, so a later reprocess may hold the same span again.
- With SponsorBlock voting enabled, a thumbs up also upvotes the SponsorBlock segments cut from a YouTube episode, in the background (see [YouTube Feeds](youtube-feeds.md#voting-on-sponsorblock-segments)).
- Deselect **Confirm all cuts and dismiss held ones** to store a thumbs up without any of this.

Clearing a rating removes the thumb and the comment; confirmations already recorded remain. Episodes rated with the earlier 1 to 5-star scale show 5 stars as a thumbs up and 1 to 4 stars as a thumbs down, with notes retained.

Opening the episode page with `?rate=up` or `?rate=down` applies that rating on load. The optional **Thumbs up** and **Thumbs down** links in feed descriptions open the page this way. Opening it this way also shows an Undo button and removes the parameter from the address. `?rate=down` also moves focus to the comment box. The older `?rate=5` still works as up, and `?rate=1` to `?rate=4` as down.

Ratings and their notes are part of the diagnostics download, which includes up to 500 rated episodes in the chosen range, with how many segments were cut, kept, and held.

### Episode actions and job state

Process, Reprocess, Re-detect Ads, and Recut take their enabled state from the server's view of whether a job is queued or running, not from the episode's stored status. In the UI:

- The action button retains one label per episode. An episode processed before always reads Reprocess, even when queued again with its status back at pending. Buttons share a fixed minimum width, so a column of them lines up.
- When a run owns the episode, the controls are disabled. The API responds to a duplicate submission with the same job state rather than a bare error, so the page reconciles rather than showing a failure.
- An episode waiting in the run queue shows a purple "queued" badge. Pending means eligible for work; queued means work has been scheduled.

Error states are scoped to the action that produced them:

- A failed correction in the review panel (Confirm, Confirm trimmed, or Not ad) marks only the clicked button.
- A rejected reprocess shows the server's message.
- A failed run shows its reason under the episode title on the history page and in the episode page header. In the Processing stats table, the word "failed" is a button that expands the error text inline with a Copy error action.

### Manual approval

When Require manual approval applies to a feed, a processed episode shows an amber "Awaiting approval" badge in the episode header with an **Approve and publish** button. The episode also shows an "awaiting approval" chip in episode lists. The feed card shows "N awaiting approval". Approving adds the episode to the served feed immediately. A recut also approves the episode. The same episodes can be approved in bulk from Queue > Episode review. The Episode Awaiting Approval notification event fires when an episode starts waiting.

### Feed Display Title

Each feed's title is editable. On the feed detail page, click the pencil alongside the feed name, type a new name, and Save. Subscribers see this name in their podcast app: MinusPod rewrites the `<title>` in the served RSS and leaves the source feed's title untouched. A "Custom" badge marks an override; saving the field blank drops back to the source title.

Titles are capped at 500 characters and collapsed to a single line. Newlines and control characters are stripped to keep the feed well-formed. Saving regenerates the served feed, so the name updates on the app's next refresh.

### Feed Display Description

The description under the feed name has a separate pencil. Edit it in the text box and Save. Subscribers see it as the channel description, and the source feed's description is untouched. A "Custom" badge marks an override, and **Reset to source** drops back to the source description. Descriptions are capped at 10000 characters and retain their line breaks. Saving regenerates the served feed.

### Sponsors and Normalizations

The list of known sponsors lives on the Patterns page under the Sponsors tab (the old `/sponsors` address still redirects there, keeping any `?q=` search). It shows each sponsor with its linked ad-pattern count, created date, and last-matched date. Long names, aliases, and categories wrap, and a sponsor with no aliases or category shows `-`. On narrower screens, each sponsor is a card. You can add and edit a sponsor's name, aliases, and category, toggle it active or inactive, search by name, and reveal inactive sponsors.

The Source filter above the list switches between All, Local, and AdSieve. The selection is retained in the page address.

- **Local** (Default): the list described above.
- **AdSieve**: the sponsor list the last sync copied from the AdSieve server, each with its aliases and its pattern count on the network, marked with an AdSieve badge. These rows are read only, with no edit, delete, or active control, and detection never reads them.
- **All**: both kinds. A sponsor you have that AdSieve also lists appears once, as your row marked Also on AdSieve, and AdSieve-only sponsors follow as read-only rows.

Search and sorting cover both kinds, and the count above the list follows the filter. When AdSieve sync is disabled or no list has yet been fetched, a short note indicates which in place of the AdSieve rows. The list appears with the next sync.

A sponsor can also have a segment category. Every read that names the sponsor is then filed under that category, whatever the detector called it. The marker takes it before the per-category action is applied, and existing patterns for the sponsor show and match with it. The pass-1 prompt hint states that category, and a pattern learned from a cut stores it. Use it for a host's own product that the model continues to label as a paid sponsor: set the sponsor to Self-promo once rather than re-categorizing each learned pattern.

In the Patterns export dialog, a readiness warning that names the sponsor spelling AdSieve lists (for example, `Acme Co`) includes a **Use Acme Co** button. The button appears in the review step and in a pattern's Share tab. It applies that spelling as the sponsor for this submission only, the same edit as **Edit sponsor**, and the check runs again. The summary before review shows the suggested spelling in the warning text.

Deleting a sponsor is permanent. Ad patterns linked to it are not deleted: their sponsor link is cleared, so no pattern data is lost. The confirmation dialog shows how many patterns will be unlinked first.

Name normalizations live in Settings > AI and transcription > Transcript normalization: regex rules that rewrite messy or inconsistent sponsor names into one canonical form before matching. An example is collapsing `ag 1`, `ag-1`, and `ag one` to `ag1`. The rules correct any misheard Whisper output, sponsor names included.

#### Normalization regex format

Each rule has two fields: `terms` (the regex to find) and `canonical` (the replacement). Rules are Python regular expressions applied with `re.sub` and the case-insensitive flag, so matching ignores case. Specifics:

- The text is lowercased before the rules run, so write `terms` against lowercase. After all rules run, runs of whitespace are collapsed to single spaces.
- Patterns are not anchored: they match anywhere in the text. Add `^` and `$` to anchor to the whole string.
- The replacement's casing determines what the rule does. An all-lowercase `canonical` (e.g., `ag1`) only canonicalizes the name used for matching. A `canonical` containing an uppercase letter (e.g., `Wegovy`) also acts as a transcript display correction, rewriting the visible transcript while preserving the casing around the match.
- The regex is validated when you save a rule; an invalid pattern is rejected with an error.
- `category` is one of `sponsor`, `url`, `number`, or `phrase`.

The API exposes these fields as `terms` and `canonical`; the older names `pattern` and `replacement` are still accepted when writing a rule.

### Ad Review Modes

The ad editor supports two review modes, selected by a toggle above the ads list:

- **Processed** (Default): plays the post-cut output so you can verify what the final listener will hear. Ad timestamps map onto the new timeline.
- **Original**: plays the pre-cut download at the ad's original timestamps, so you can hear exactly what was removed.

Original mode requires the pre-cut audio to have been retained. The "Keep original audio for ad boundary review" toggle under Settings > Data and security > Storage and retention controls that (Default: on). Keeping originals roughly doubles per-episode storage; disable it if disk is tight. The toggle is disabled (with a tooltip) until you reprocess.

Any single feed can override the retention window and the keep-original toggle on its settings page; see [Configuration > Per-feed retention](configuration.md#per-feed-retention).

The same section has "Retain original audio for: N days" (Default: the processed retention). Set a smaller number to drop the pre-cut copy sooner while retaining the processed file for the full period. The server caps it at the processed retention, and the input is disabled when "Keep original audio" is disabled.

"Keep never-downloaded episodes for" and "Keep after first download for" keep episodes that a podcast app has not yet downloaded past the normal window. See [Unfetched-episode retention](configuration.md#unfetched-episode-retention).

The episode page has three tabs, retained in the URL as `?section=`.

- **Ads** (Default): stacks the detected ads, held detections, kept segments, detections not cut, and cue matches. Jump links sit at its top when two or more exist, the rating card at its bottom, and a warning pill shows the held count. A `?rate=` review link opens this tab at the rating card.
- **Transcript**: shows the reader in place (a global search hit opens it at the matching line, from `?t=<seconds>`). A source select chooses Original (full pre-cut text) or Processed (what is served), and every segment shows its timestamps. A search box marks each match, and a start and end time window narrows the range. On the original, a Highlight ads checkbox tints the rows that were cut and names the sponsor. With a search term set, the Context control shows one or three neighboring segments around each match, muted so the match stands out. Each match has a Show in transcript button that opens the full transcript at that segment and flashes it; a Back to matches link returns to the results. Previous and Next in the footer, or Enter in the search box, step through the matches.

On the Ads tab, a row with a saved correction displays a **Remove correction** button. The button appears on any corrected row under Detections not cut. It also appears on a cut ad that was marked not an ad or had its boundaries adjusted. Removing a correction deletes only that record: patterns, fingerprints, and audio remain unchanged until the next re-detect or recut. Under Detections not cut, a row that was marked not an ad retains its pencil button and a **Confirm** button. A confirmed row displays **Recut now** if the original audio is retained. When a job is queued or running for the episode, these buttons are disabled, and each tooltip shows the reason.

### Waveform Ad Editor

The editor is a wavesurfer.js waveform for reviewing and adjusting ad detections. Drag the green start and red end pins to set boundaries. On an ad that is already cut, Confirm enables once a boundary moves and saves the adjustment; the audio changes at the next Reprocess > Recut audio. Seconds that an adjustment adds to an ad are cut even if a neighboring part marked **Not ad** or trimmed covers them, in either save order. A **Not ad** saved later that lies wholly inside the added seconds takes precedence.

- **Playback**: an orange playhead, 1x to 20x zoom (slider or mouse wheel), and a transport bar (skip back, rewind 10s, play, forward 10s, skip forward, stop). A speed dropdown (0.5x to 2x) is alongside play.
- **Scrubber**: a full-episode scrubber under the zoom slider jumps anywhere regardless of zoom. It shows a muted gray band for the visible slice, a primary-color fill tracking playback, and a thumb at the current position. Click or drag to seek; Arrow keys nudge by 5s (Shift = 10s); Home and End jump to the ends.
- **Opening**: Edit Ads opens centered on the detected ad with about 30s of context; Add new ad opens with the entire episode visible. Playback auto-seeks to about 2 seconds before the ad start when you open or switch ads.
- **Time inputs**: typing a time outside the current waveform window expands the window to include the pin. The Selection inputs clamp only to episode bounds; Start before End and at least 1s are validated on Save, with a red border and an inline error.

Each ad shows why it was flagged, the confidence percentage, and the detection stage. The selection readout shows the current bounds plus the originals if you moved a pin. An INSIDE AD badge lights up when the playhead sits between the pins.

A header row above the waveform toggles Processed / Original and jumps into create mode with `+ Add new ad`. The Processed / Original toggle is separate from the page-level toggle: this one applies to what plays in the editor. Waveform colors follow the active theme.

Sponsor is an autocomplete combobox seeded from the known-sponsor catalog plus sponsors used recently on this podcast. Typing filters the list; clicking a row fills the field. A new name can be typed and submitted.

On mobile, the layout stacks vertically, and the keyboard hint footer goes away. On desktop: `Space` plays or pauses, arrow keys nudge the focused pin, and the mouse wheel zooms anchored on the cursor. Also on desktop, `C`, `R`, and `S` confirm, reject, and skip. Clicking the dimmed backdrop closes the editor in review mode; backdrop-close is disabled in create mode so an in-progress entry is not lost.

### Adding a New Ad

If the detector missed one, click `+ Add new ad` from the episode page header or from the same button inside the editor modal. The editor opens in create mode against the original (pre-cut) audio.

The modal has two input modes, toggled by a tab strip at the top:

- **By audio** (Default): enter start and end timestamps or drag the pins on the waveform. The text template auto-populates from the transcript span between your bounds.
- **By text**: the original transcript renders with word-level Whisper timestamps. Select a span of text; the resolved word boundaries populate the start and end timestamps and the template. A search box with `N of M` navigation jumps between matches. The selected text remains highlighted on mobile as well. **Add another span** freezes the current selection as a chip with its time range and a remove control, and clears the selection so you can mark a second run elsewhere. Spans that overlap or sit within a second of each other merge when frozen.

Switching tabs preserves your selection. Select a sponsor from the autocomplete or type a new one. A Category select classifies the span (sponsor, cross-promo, self-promo, and the rest). The category is stamped on both the manual marker and the pattern created from it, and each feed's segment actions determine what happens to future matches. Left as Uncategorized, the pattern resolves as Sponsor. The optional Reason field is available in both modes and shared across every span in a multi-span submission.

With one span, saving creates a new pattern with `created_by='user'` and writes a `'create'` correction so the pattern matcher picks it up on future episodes.

With more than one span, each uses its selected transcript text rather than a shared editable template, and the button reads "Mark ad (N spans)":

- Each span requires at least 50 characters of transcript, checked before submission.
- Each submits as a separate `'create'` correction, one after another in time order.
- If one fails, submission stops. The modal remains open and lists which spans saved and which failed, so you can retry only the rest. Saved spans remain recorded when you adjust unsaved selections.
- Sponsor, category, reason, and scope remain fixed after the first successful save. Selections and shared fields are disabled while saving.

The Patterns page tags manually created patterns with a `Manual` badge and adds an Origin filter (All / Auto / Manual).

### Ad Review tab

The Patterns page has four tabs: Patterns, Detected Ads, Ad Review, and Cleanup. See [Pattern Cleanup](pattern-cleanup.md) for reviewing suggested pattern edits. The Ad Review tab lists ad detections across all your podcasts so you can triage them without opening each episode.

Each row covers one detected segment: podcast name, episode title (linked to the episode page), publish date, start and end timestamps and duration, sponsor name, confidence score, detection stage, status, and resolution.

#### What the badges mean

A row shows up to three badges, and each answers a different question.

| Badge | Question it answers | Meaning |
|---|---|---|
| Accepted | What did the audio do? | The span was cut out of the published file |
| Not cut | What did the audio do? | The span is still in the file |
| Pending | What did the audio do? | The episode is still processing |
| Confirmed | What did you decide? | You said this is an ad |
| Not ad | What did you decide? | You said it is not |
| Kept | Why was it left in? | Its category resolves to keep, so it was never a candidate to cut |
| Adjusted | Did the reviewer move it? | The ad reviewer moved the boundaries; hover the badge for the span it started from |

A detection you have not yet decided on receives no second badge.

"Not cut" is what happened to the audio: a span can be left in because the validator rejected it, you dismissed it, or its category is set to keep. "Not ad" is your recorded judgment.

A Detection Statistics card above the filters shows totals by status and resolution across all podcasts. On phones, the list renders as stacked cards rather than a table, with a sort control in the filter bar. Row controls vary by width:

- Below 640 px: icon buttons (Play, Confirm, Not ad, Split, Edit) with the category select alongside them, or below them when less than about 6 rem is left.
- From 640 px up to the table layout: text labels in one row that wraps when it runs out of room.
- The category select always comes last, after Edit. In the table layout, the controls sit in fixed columns, so they line up from row to row.

The tab opens with "Needs review" selected: detections held for review with no correction recorded. Detections the validator left uncut are under "Not cut". The other options are Accepted and All.

Segments left in by their category are not in "Needs review": the feed's segment actions already settle them, and the corrections endpoint rejects a verdict on one. Change the category to move one, or find them under "Not cut" and All.

A podcast dropdown narrows the list to one feed. The Reviewer dropdown, on this tab and on Detected Ads, shows only rows whose span the ad reviewer moved, or only rows it left where they were. The search box filters by sponsor name or detection reason. The list shows 20 rows per page.

Each row has up to five actions:

- **Play** - auditions the pre-cut audio for that segment in the browser. Appears only when the original is retained (see Settings > Data and security > Storage and retention). Click again to pause.
- **Confirm** - records a confirm correction and marks the episode for a recut.
- **Not ad** - records a rejection.
- **Category** - sets the segment category, which determines whether the span is cut, beeped, or left in. It is the only action on a row left in by its category.
- **Edit** - opens the waveform editor to adjust the ad boundaries before deciding.

Confirm and Not ad appear only for a detection still awaiting a decision, never on one left in by its category. Recording a decision does not recut the episode on the spot: it marks the episode. An Apply recuts button above the list rebuilds every waiting episode once, however many decisions it collected. The same button appears on a feed page, covering only that feed's episodes.

Corrections use the same per-episode endpoint as the episode page, so decisions feed pattern learning the same way.

### Cleanup tab

The Patterns page's Cleanup tab lists suggestions from Pattern Cleanup (Settings > Detection > Pattern cleanup). A badge on the tab shows the pending count. Filter by kind (Trim, Split, Rename, Retire, Flag) and status (Pending, Approved, Rejected, Undone). A change applied automatically shows an "Applied automatically" badge and can be undone here. When a trim disabled the old audio fingerprint, the card indicates this, and that the pattern still matches by its text and that Undo re-enables the fingerprint.

Each card shows the sponsor, scope, podcast, confidence, and reasons. Expand Original pattern text to check a suggestion against its source. Source context is also available when the original transcript was retained. Trims show removed text alongside the retained copy, and a combined trim and rename shows both changes. Split cards show the proposed pieces, and retirement and false-positive flags show the relevant statistics.

Approve or Reject a pending suggestion, or Undo an approved one. Load older suggestions reaches earlier decisions. Select all and bulk actions apply to the loaded pending rows. On mobile, a dropdown replaces the kind filter chips. See [Pattern Cleanup](pattern-cleanup.md) for validation rules, undo conflicts, and force recheck behavior.

### Audio Cue Templates

If a show plays a recurring ding or stinger around its ad breaks, MinusPod can learn that sound and snap cuts to it. Marking a cue, the find-audio-cues scan, the cross-episode scan, the window optimizer, cue types, and cue management are covered in [Audio Cue Detection](audio-cues.md). Each template row shows its last match date. A template that has matched before but produced no above-threshold matches in the feed's last 5 episodes receives an amber "quiet" badge on its row. This surfaces a publisher swapping their stinger before a cue-only feed silently stops cutting ads.

### Held for Review

A held detection from the queue to the waveform editor: play the span, confirm it, and watch the recut.

https://github.com/user-attachments/assets/d319a4be-6ee0-4b88-922c-f5fc994aed6e

Ads that cannot auto-cut are held rather than cut; see [How It Works > Held for Review](how-it-works.md#held-for-review) for the causes. The episode publishes with the audio intact, and the Episode Pending Review notification event fires when an episode finishes with held ads (Settings > Data and security > Notifications). Held ads appear on the episode page in an amber "Held for Review" section with two actions per row:

- **Confirm** - stores a confirm correction. On the last undecided held ad, with the original retained, it reads **Confirm and recut** and recuts immediately. Otherwise, the decision waits for **Apply N confirmed and recut**, or for the next reprocess when no original is retained.
- **Not ad** - records a rejection and leaves the audio unchanged. On a non-sponsor category, it reads **Keep**, and Confirm names the category (for example, **Confirm intro**).

A thumbs-up rating dismisses every held ad on the episode without recording a rejection pattern.

When the original audio is retained, a pencil button alongside play opens the ad in the waveform editor to drag the boundaries before confirming. Confirming with moved boundaries cuts only the span inside the pins. If the hold came from the ad reviewer proposing a boundary past the detected span, confirming at that position is accepted as well.

When the ad reviewer proposed a narrower span, the row offers a trimmed confirm that approves only that span. If the hold is a remainder carved out of a larger detection, the proposal is dropped or clamped to the remainder. The trimmed button is hidden when the proposal does not overlap the held span. Changing the category in the editor records the new category and keeps the ad held; it does not confirm it.

The episode list shows an amber "N held" chip for any episode with pending held ads.

A gap the upstream transcript differential found but no other stage backed shows an "Upstream transcript omits this span" chip. An ad another stage found that the differential corroborates shows a "Corroborated: transcript" badge. When the stage ran, the episode header shows a "Transcript diff: N gaps" pill (or "no gaps", "unreliable", "empty", or "failed"); hover it for the match percentage. When pass 2 confirmed only part of a gap, the ad reviewer checks the rest once and releases each piece it confirms; any other piece remains held. See [Transcript Differential](how-it-works.md#transcript-differential).

### Partial Detection

When the AI detection pass fails but pattern and cross-fetch evidence already produced cuts, the episode still publishes. An amber "Partial detection" badge appears in the episode header (hover for the failure reason). A warning banner explains that some ads may remain, with a **Re-run detection** button that reprocesses using the LLM. See [How It Works > Partial Detection](how-it-works.md#partial-detection) for when this happens and the automatic follow-up re-detect.

### Processing stats

Every processing run records what it worked with, and the **Processing** tab on the episode page shows it, with the run logs below. Each row shows when the run started, the MinusPod version that made it (blank for runs recorded before 2.78.4), downloaded length, LLM detection window count, and hits per stage. It also reports the final cut, held, and kept split, ad time removed, second-scan result, and token cost. Recuts omit detection details but retain timing for the work they perform. The **File size** row in a run's Ads and audio panel shows the downloaded file size and the processed file size, for example, "512.3 MB to 498.1 MB". Runs recorded before the sizes were kept show "-".

Completed runs show a chapter warning when generation used a fallback, with the reason in the run details. If manual chapter regeneration fails, existing chapters remain in place and the episode reports the error.

Timing columns:

- Durations use clock formatting (`M:SS` or `H:MM:SS`).
- Run time is elapsed wall-clock time through saving the episode and feed. Audio length is the length of the downloaded copy.
- Chapters runs within Assets, so it sits under that row. FFmpeg time is spent within the other stages, so it is listed apart and sums every FFmpeg task in the run, including retries.
- The remaining rows do not overlap. Time between stages counts toward run time but appears in no row.
- A stage configured not to run shows Skipped. A missing time in another measured run shows Unavailable; a run saved before timing was recorded shows Timing unavailable.

Feeds with dynamic ad insertion serve a different copy per download. The Audio length column shows it, and a note calls out when the copy differs from the duration the feed declares. The episode header shows an amber "Low ad yield" badge with the numbers. It appears when a run removes far less ad time than the feed's recent average and than the low end of its recent episodes. The badge keeps a lightly filled download from reading as a detection failure.

<a id="low-ad-yield-action"></a>**Low ad yield action.** The same comparison (ad seconds removed against the feed's recent average) can start a rerun. Set it in Settings > General > Global defaults under **When an episode detects fewer ads than usual**, or per feed under **Low ad yield** in Feed Settings. The choices are **Do nothing** (Default), **Redetect ads**, **Reprocess**, and **Full analysis**. It fires at most once per episode, only after a run the pipeline started (not a manual reprocess), and never with LLM provider None or in Cue-only mode. See [Environment Variables](environment-variables.md).

<a id="reprocess-corrections-policy"></a>**Episode corrections on reprocess.** Set this in Settings > General > Global defaults. It determines whether Reprocess, Full reprocess, and Re-detect ads discard the episode's saved corrections (confirmations, trims, rejections, and manual ads) before detection runs. The choices are **Keep corrections** (Default), **Discard corrections**, and **Discard if original is kept**, which discards corrections only if the original audio is retained. Only a rerun that you start discards corrections; automatic reruns and Recut audio always retain them. Patterns are not deleted. Discarded rejections no longer suppress similar text in the feed's other episodes, and the discarded corrections no longer count on the Stats page.

Completed episodes also state the verification result under the header: whether the second scan of the output audio found anything left to cut.

Expanding a run shows its per-phase cost breakdown: one row per pipeline phase with the provider it routed to, the model that responded, input and output tokens, and cost. Cache and reasoning token columns appear only when a run has them. A phase that retried onto a different model contributes more than one row. Detection and verification are listed even when they did not run, labeled Skipped, Not applicable, or Unavailable. A run recorded before the cost ledger existed, or a recut, shows "Breakdown unavailable" and retains only its recorded total.

The episode header shows up to three spend readouts:

- **Active run**: when a run is in flight, updated from the ledger as it spends.
- **Latest run**: the most recent attempt, a failed one included.
- **Total spend**: the episode's recorded ledger spend, reading "Recorded so far" when processing. Calls made before the ledger existed are not included.

When some calls in a figure have no resolved price, the readout shows "known spend" and an amber **Incomplete** chip marks it because the amount is a floor. Setting a price for the model (Settings > AI and transcription > AI models) lets subsequent calls resolve their cost. Setting a price does not reprice finalized calls or clear their Incomplete status. On the Stats page, the Incomplete chip on an episode's cumulative spend is a button listing the calls behind the figure. The list has one row per recorded attempt with its phase, provider and account slot, model, outcome, tokens, cost or "Unknown", and timestamp.
### Search index

Search reads a full-text index. Changes to shows, episodes, transcripts, patterns, and sponsors are journaled and applied every 6 hours, so new content may take up to 6 hours to appear in search results. The index is rebuilt in full once a week. A refresh is postponed (up to 12 hours) when an episode is processing. Descriptions are indexed as plain text, so snippets show no HTML tags.

### Filters and date ranges

System One calls and Pattern Cleanup activity have separate Stats cards and jump links. Both use the LLM spend filters: date range, podcast, provider, and model. The summary cards and charts have a separate podcast filter.

Filter labels sit above controls in aligned columns on Stats, History, Sponsors, and Patterns. From and To remain on one row on narrow screens. Clearing either date removes only that bound; both select whole days, endpoints included. An invalid range is flagged when From is later than To.

### LLM cost ledger

The Stats page has an **LLM cost ledger** card with two paginated tables. Both tables cover the same record of every LLM call, including calls made by runs that later failed or were canceled.

One filter bar drives both tables and the summary line above them:

- **From** and **To** dates select whole days, inclusive at both ends, so the same date twice gives that entire day. The page uses your browser's time zone. API clients choose the time zone with the `tz` query parameter; without it, the days are UTC. They are not a timestamp range.
- **Podcast** narrows to one show.
- **Provider** and **Model** options come from the ledger, scoped by the date and podcast filters already set. The list is complete rather than paginated. Choosing a provider clears the model selection, since the model list belongs to the provider.

Above the tables, a line states what the figures cover: "Lifetime spend (all recorded runs)" with no date filter, or an interval description naming the bounds. Changing any filter returns both tables to page one.

The filters, both tables' sort columns and directions, and both page numbers live in the page's URL, so reloading restores the view and the address is shareable. Only filter values, sort keys, and page numbers are written, and defaults are omitted.

The SponsorBlock section shows what SponsorBlock marks did for YouTube episodes: segments cut, time removed, segments by category, and lookups still waiting, watching, or given up. The section also shows the segments you submitted and the votes you sent. It reads stored data and ignores the filters, like the AdSieve section. See [YouTube Feeds](youtube-feeds.md#sponsorblock-statistics).

A row of section links under the Stats heading puts the ledger one tap away on a phone. The links jump to Overview, Charts, Reviewer, Addressing, Audio cues, Spend, System One, Cleanup, Downloads, AdSieve, SponsorBlock, or Podcasts. Links are listed only for sections on the page.

The AdSieve section ends with a Network group for the entire AdSieve network, not this instance. It lists patterns, sponsors, shows, active users (hint "Pattern or vote accepted"), and patterns added in up to the last 7 UTC days (oldest first). It also lists the time of the latest change and the patterns by tier and by category. A caption shows when the totals were last fetched. When AdSieve sync is disabled or no totals have yet been fetched, the group shows one line that indicates this, and the rest of the section is unchanged.

**Provider and model usage** lists one row per provider and model combination, so a model ID served by two providers remains two rows. Each row shows call count, distinct episodes, input and output tokens, cost, and these columns:

- **Coverage**: "Fully priced" when every call in the row had a resolvable price, and "3 of 12 unpriced" otherwise, the same condition the episode page marks as Incomplete.
- **Cache hit**: the share of input tokens served from the prompt cache (cache reads over input tokens), "-" for a model with no cache traffic. Hovering shows the cache read, cache write, and input token counts. The contributing calls list and the per-run phase breakdown include the same column.

Expanding a row shows its detail, including cache read, cache write, and the hit rate. Every column is sortable server-side, so sorting spans the entire result rather than the current page.

**Episode costs** lists one row per episode with its podcast, the models used, how many runs it took, the latest run's cost, and its cumulative cost. Each row also shows when the episode last spent anything. The two cost figures diverge once an episode has been reprocessed. The latest-run figure always describes the actual latest run and is not narrowed by the provider or model filter. The cumulative figure sums only the runs matching every filter. Each row links to its episode.

#### Downloads section

The Downloads section sums up podcast app downloads of your episodes. It uses the same date range and podcast filter as the Spend section. A download is one History > Downloads row, so repeat requests from one client within 15 minutes count once. Requests counts every raw request.

- Four tiles show Downloads, Requests, Unique clients, and Episodes downloaded.
- Downloads per day is a bar chart with one bar per day. Days with no downloads show as zero.
- By subscriber key has one row per key, up to the 50 with the most downloads: label (or "Unlabeled"), podcast, downloads, requests, distinct IPs, and last seen time. A revoked key shows a Revoked badge. Downloads made without a subscriber key are one row named "No subscriber key". Many distinct IPs on one key may mean that the key is shared.
- Top podcasts and Top clients list the ten with the most downloads. Clients whose user agent is on the blocked list are excluded from Top clients and shown in a separate Blocked clients list.

Only days within the download history retention window are counted, and the section shows how many days are retained. If download history is disabled, the section indicates this and links to Settings. A subscriber key name or a podcast title opens History > Downloads filtered to it, with the same date range.

### Screenshots

#### Dashboard
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/dashboard-desktop.png" alt="Dashboard on desktop" width="500"> | <img src="screenshots/dashboard-mobile.png" alt="Dashboard on a phone" width="200"> |

#### Themes
Every theme and mode on the dashboard. Select one under Settings, Appearance.

<img src="screenshots/dashboard-themes.png" alt="The dashboard in every theme, light and dark" width="700">

On a device with a side display cutout, Settings > Appearance also offers **Use full width beside a side cutout** (Default: off). When it is disabled, the page keeps clear of the cutout. Enabling it lets page content and the bottom tab bar extend into the area beside it. With it enabled, the header, status bar, menus, dialogs, toasts, and the Back to top button remain inside the safe area. The choice is stored in this browser only.

#### Feed Detail
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/feed-detail-desktop.png" alt="Feed detail on desktop" width="500"> | <img src="screenshots/feed-detail-mobile.png" alt="Feed detail on a phone" width="200"> |

#### Episode Detail
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/episode-detail-desktop.png" alt="Episode detail on desktop" width="500"> | <img src="screenshots/episode-detail-mobile.png" alt="Episode detail on a phone" width="200"> |

#### Detected Ads
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/ads-detected-desktop.png" alt="Detected ads on desktop" width="500"> | <img src="screenshots/ads-detected-mobile.png" alt="Detected ads on a phone" width="200"> |

#### Ad Editor
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/ad-editor-desktop.png" alt="Ad editor on desktop" width="500"> | <img src="screenshots/ad-editor-mobile.png" alt="Ad editor on a phone" width="200"> |

#### Ad Patterns
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/patterns-desktop.png" alt="Ad patterns on desktop" width="500"> | <img src="screenshots/patterns-mobile.png" alt="Ad patterns on a phone" width="200"> |

#### Sponsors
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/sponsors-desktop.png" alt="Sponsors on desktop" width="500"> | <img src="screenshots/sponsors-mobile.png" alt="Sponsors on a phone" width="200"> |

#### History
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/history-desktop.png" alt="History on desktop" width="500"> | <img src="screenshots/history-mobile.png" alt="History on a phone" width="200"> |

#### Stats
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/stats-desktop.png" alt="Stats on desktop" width="500"> | <img src="screenshots/stats-mobile.png" alt="Stats on a phone" width="200"> |

#### Queue
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/queue-desktop.png" alt="Queue on desktop" width="500"> | <img src="screenshots/queue-mobile.png" alt="Queue on a phone" width="200"> |

#### Settings
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/settings-desktop.png" alt="Settings on desktop" width="500"> | <img src="screenshots/settings-mobile.png" alt="Settings on a phone" width="200"> |

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
