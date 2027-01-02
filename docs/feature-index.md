# Feature index

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Feeds and sources](#feeds-and-sources)
- [Episode filters and retention](#episode-filters-and-retention)
- [Transcription](#transcription)
- [Ad detection](#ad-detection)
- [Processing modes and reprocessing](#processing-modes-and-reprocessing)
- [Review and corrections](#review-and-corrections)
- [Cutting and audio](#cutting-and-audio)
- [Served feed and Podcasting 2.0](#served-feed-and-podcasting-20)
- [Processing queue and scheduling](#processing-queue-and-scheduling)
- [LLM providers and failover](#llm-providers-and-failover)
- [Patterns and AdSieve](#patterns-and-adsieve)
- [Web interface](#web-interface)
- [Notifications, webhooks and API](#notifications-webhooks-and-api)
- [Security, backups and data](#security-backups-and-data)
- [Deployment and images](#deployment-and-images)

---

## Feeds and sources

| Feature | What it does | Where |
|---|---|---|
| Podcast search | Finds shows from Add feed via iTunes or Podcast Index | [Finding feeds](feeds-and-usage.md#finding-podcast-rss-feeds) |
| YouTube feeds | Turns a playlist or channel into a podcast feed | [YouTube feeds](youtube-feeds.md#what-a-youtube-feed-is) |
| YouTube one-offs | Collects single YouTube links in a single feed | [One-offs](youtube-feeds.md#one-offs) |
| SponsorBlock cuts | Cuts YouTube ads from community SponsorBlock marks | [What determines the cuts](youtube-feeds.md#what-determines-the-cuts) |
| SponsorBlock voting | Votes on the SponsorBlock segments used for an episode | [Voting](youtube-feeds.md#voting-on-sponsorblock-segments) |
| SponsorBlock submission | Submits ads you confirmed to SponsorBlock | [Submitting](youtube-feeds.md#submitting-confirmed-ads-to-sponsorblock) |
| yt-dlp updates | Keeps the YouTube downloader current | [yt-dlp](youtube-feeds.md#yt-dlp) |
| YouTube cookies | Passes your cookies to YouTube downloads | [Cookies](youtube-feeds.md#cookies) |
| Local feeds | Builds a feed from your own audio files | [Local feeds](local-feeds.md#creating-a-local-feed) |
| Bulk archive import | Imports many audio files into a local feed at once | [Bulk import](local-feeds.md#bulk-import) |
| Recents feed | Serves a single combined feed of processed episodes from all your feeds | [Recents feed](configuration.md#recents-feed) |
| Auto-process | Queues new episodes published within the auto-process window, 48 hours by default | [Auto-process window](configuration.md#auto-process-window) |
| Feed refresh and Podping | Refreshes feeds at each show's pace and on Podping announcements | [Feed refresh and Podping](configuration.md#feed-refresh-and-podping) |
| Episodes processed on add | Queues the latest N episodes of a new feed regardless of age, once | [Auto-process window](configuration.md#auto-process-window) |
| Dormant feeds | Pauses auto-process for feeds nobody requests | [Dormant feeds](configuration.md#dormant-feeds) |
| Source feed URL edit | Edits a feed's upstream URL after fetching the new one to validate it | [Source feed URL](web-interface.md#source-feed-url) |
| OPML export | Exports original or ad-free feed URLs, with local or Culvert addresses | [OPML export](web-interface.md#opml-export) |
| gPodder sync | Pushes your feed URLs to a gPodder server | [gPodder sync](gpodder-sync.md#what-it-does) |
| Audiobookshelf sync | Sends new episodes to an Audiobookshelf library as they finish processing | [Audiobookshelf sync](audiobookshelf-sync.md#what-it-does) |
| Audiobookshelf episode limit | Deletes the oldest episodes in Audiobookshelf when the episodes MinusPod sent take a podcast over its limit | [The episode limit](audiobookshelf-sync.md#the-episode-limit) |

## Episode filters and retention

| Feature | What it does | Where |
|---|---|---|
| Title blacklist | Skips episodes whose title matches a pattern | [Title blacklist](configuration.md#title-blacklist) |
| Only include by title | Processes only episodes whose title matches | [Only include episodes by title](configuration.md#only-include-episodes-by-title) |
| Skip by description | Skips episodes whose description matches a pattern | [Skip episodes by description](configuration.md#skip-episodes-by-description) |
| Duration filters | Skips episodes outside an RSS duration range | [Episode duration filters](configuration.md#episode-duration-filters) |
| Blocked user agents | Stops chosen clients from triggering just-in-time processing | [Blocked user agents](configuration.md#blocked-user-agents-for-just-in-time-processing) |
| Per-feed retention | Overrides global retention for one feed: N days or archive | [Per-feed retention](configuration.md#per-feed-retention) |
| Unfetched-episode retention | Keeps never-downloaded episodes past the normal retention window | [Unfetched-episode retention](configuration.md#unfetched-episode-retention) |

## Transcription

| Feature | What it does | Where |
|---|---|---|
| faster-whisper | Transcribes in the container on GPU or CPU | [Whisper](transcription.md#whisper-faster-whisper) |
| Parakeet | Transcribes locally with Parakeet TDT, the recommended local backend | [Parakeet](transcription.md#parakeet) |
| Remote Whisper APIs | Sends audio to whisper.cpp, Groq, OpenAI, or OpenRouter | [Remote Whisper APIs](transcription.md#remote-whisper-apis) |
| Parakeet on Apple Silicon (untested) | Calls a Parakeet server running natively on a Mac, with a compose file | [MinusPod on Apple Silicon](apple-silicon.md) |
| Intel GPU (OpenVINO) | Offloads Whisper to an Intel GPU | [OpenVINO](transcription-openvino.md#how-it-fits-together) |
| AMD GPU (ROCm) | Runs whisper.cpp on an AMD GPU | [AMD GPU](amd-whisper.md#how-it-fits-together) |
| Transcription language | Pins a language globally or per feed | [Language](transcription.md#transcription-language) |
| Whisper pool | Transcribes several episodes at once on a remote backend | [Whisper pool](configuration.md#whisper-pool) |
| Transcript normalization | Corrects recurring transcript errors before detection | [Sponsors and Normalizations](web-interface.md#sponsors-and-normalizations) |
| VTT transcripts | Publishes a WebVTT transcript in the served feed | [Transcripts](feeds-and-usage.md#transcripts) |

## Ad detection

| Feature | What it does | Where |
|---|---|---|
| LLM detection | Finds ads in the transcript in overlapping windows | [Sliding windows](how-it-works.md#sliding-window-processing) |
| Verification pass | Re-transcribes the cut audio to catch missed ads | [Verification pass](how-it-works.md#verification-pass) |
| Ad reviewer | Confirms, adjusts, or rejects each ad before the cut | [Ad reviewer](configuration.md#ad-reviewer) |
| Audio analysis | Uses loudness and transitions as detection evidence | [Audio analysis](how-it-works.md#audio-analysis) |
| Audio fingerprinting | Recognizes ads you marked before by their sound | [Audio fingerprinting](configuration.md#audio-fingerprinting) |
| Cross-fetch differential | Compares two downloads to find inserted ads | [Cross-fetch differential](how-it-works.md#cross-fetch-differential) |
| Low ad yield action | Can rerun an episode that removed far less ad time than usual; off by default | [Low ad yield action](web-interface.md#low-ad-yield-action) |
| Transcript differential | Diffs the transcript against the publisher's ad-free one | [Transcript differential](transcript-differential.md#what-it-is) |
| Audio cue detection | Snaps ad edges to a show's chime or stinger | [Audio cues](audio-cues.md#how-it-finds-the-cue) |
| Automatic cue finding | Scans episodes for a show's recurring cues | [Finding cues automatically](audio-cues.md#finding-cues-automatically) |
| Seed sponsors | Primes detection with a list of known sponsors | [Seed sponsors](configuration.md#seed-sponsors) |
| Text recurrence hints | Flags text that repeats across a show's episodes | [Text recurrence hints](configuration.md#text-recurrence-hints) |
| Ad addressing mode | Chooses how the model points to ads in the transcript | [Ad addressing mode](configuration.md#ad-addressing-mode) |
| Detection tuning | Tunes verification, pattern-learning, and cross-fetch differential thresholds | [Detection tuning](configuration.md#detection-tuning) |
| Post-detection validation | Holds or rejects implausible detections | [Validation](how-it-works.md#post-detection-validation) |
| Cut share limit | Holds unsupported cuts that would remove too much of an episode | [Cut share limit](configuration.md#cut-share-limit) |
| Per-stage LLM tuning | Sets temperature, max tokens, and reasoning for each LLM stage | [Per-stage tuning](configuration.md#tuning-llm-behavior-per-stage) |
| Editable prompts | Edits detection prompts, each with a reset | [Ad detection settings](configuration.md#ad-detection-settings) |
| Per-feed detection notes | Gives the model free-text hints for one show | [Detection notes](configuration.md#per-feed-detection-notes) |
| VAD gap detector | Treats untranscribed gaps at an episode's start, middle, or end as ad candidates | [VAD gap detector](configuration.md#vad-gap-detector-advanced) |
| Splice check | Holds cuts of 60 seconds or more that show no edit point at their edges | [Splice check](configuration.md#splice-check) |
| Segment categories | Labels each detection with one of seven categories | [Segment categories](configuration.md#segment-categories) |
| Running without an LLM | Cuts only ads already known from patterns and marks | [Without an LLM](llm-providers.md#running-without-an-llm) |

## Processing modes and reprocessing

| Feature | What it does | Where |
|---|---|---|
| Keep content only | Marks show content and removes the rest, experimental | [Keep content only](how-it-works.md#keep-content-only) |
| Skip ad detection | Creates transcripts and chapters without cutting ads | [Skip ad detection](how-it-works.md#skip-ad-detection) |
| Cue-only mode | Cuts from cue pairs and learned patterns with no LLM call | [Cue-only mode](how-it-works.md#cue-only-mode) |
| Pass-through mode | Relays episodes with no transcription or ad removal | [Pass-through mode](configuration.md#pass-through-mode) |
| Direct mode | Lists a feed's episodes and leaves the audio with the publisher | [Processing modes](workflows.md#processing-modes) |
| Publisher transcript and chapters | Reuses the publisher's transcript and chapters on a Skip ad detection feed | [Global feed defaults](configuration.md#global-feed-defaults) |
| Reprocess modes | Reruns detection with patterns, LLM only, from the saved transcript, or as a recut | [Reprocessing](configuration.md#reprocessing) |
| Bulk episode actions | Processes, reprocesses, re-detects, deletes, or sets pass-through on up to 500 episodes | [Bulk actions](web-interface.md#bulk-actions) |

## Review and corrections

| Feature | What it does | Where |
|---|---|---|
| Held for review | Queues uncertain detections for your decision | [Held for review](configuration.md#holding-uncertain-detections-for-review) |
| Ad review modes | Reviews ads against the processed or the original pre-cut audio | [Ad review modes](web-interface.md#ad-review-modes) |
| Waveform ad editor | Adjusts ad boundaries on the audio waveform | [Waveform ad editor](web-interface.md#waveform-ad-editor) |
| Adding a new ad | Marks an ad the detector missed | [Adding a new ad](web-interface.md#adding-a-new-ad) |
| Ad review tab | Triages detections across all podcasts | [Ad Review tab](web-interface.md#ad-review-tab) |
| Apply recuts | Recuts each waiting episode once after a batch of decisions | [Apply recuts](web-interface.md#apply-recuts) |
| Manual approval | Holds a finished episode out of the feed until you approve it | [Manual approval](web-interface.md#manual-approval) |
| Episode rating | Rates an episode; a thumbs up can upvote SponsorBlock segments | [Episode rating](web-interface.md#episode-rating) |
| Review links | Adds review links to served episode descriptions | [Review links](podcasting-2.0.md#review-links-in-episode-descriptions) |

## Cutting and audio

| Feature | What it does | Where |
|---|---|---|
| Segment actions | Removes, beeps, keeps, or marks each segment category | [Segment categories](configuration.md#segment-categories) |
| Overrides for Keep and Mark | Determines what happens to known ad pattern matches and inserted ads in a category set to Keep or Mark | [Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark) |
| Short host asks | Treats subscribe asks, host promotion, and sponsor thank-yous as short ads; off by default | [Segment categories](configuration.md#segment-categories) |
| Replacement sound | Plays a short sound at each cut; a custom file can replace it | [Custom assets](security-and-storage.md#custom-assets-optional) |
| MP3 stream copy | Cuts MP3s without re-encoding where possible | [Output audio](configuration.md#output-audio) |
| Audio leveling | Evens out loudness globally or per feed | [Audio leveling](configuration.md#audio-leveling) |
| Precise cut edges | Moves cut edges into pauses so cuts avoid mid-word starts | [Precise cut edges](configuration.md#precise-cut-edges) |
| Chapter trim | Cuts chapters whose title matches a pattern, to the end or the next chapter | [Chapter trim](configuration.md#chapter-trim) |
| Cover art badge | Marks the filtered feed's artwork, grayscale for pass-through | [Cover art badge](configuration.md#cover-art-badge) |

## Served feed and Podcasting 2.0

| Feature | What it does | Where |
|---|---|---|
| Podcast namespace tags | Regenerates transcript, chapters, and related tags for the cut audio | [What MinusPod supports](podcasting-2.0.md#what-minuspod-supports) |
| Chapter modes | Chooses whether chapters come from the show or are generated | [Chapter modes](podcasting-2.0.md#chapter-modes) |
| Chapter density | Sets target length, shortest length, and maximum count of generated chapters | [Chapter density](configuration.md#chapter-density) |
| Ad chapters | Publishes marked segments as skippable chapters | [Ad chapters](podcasting-2.0.md#ad-chapters) |
| Chapters in descriptions | Lists chapters in the episode description | [Chapters in descriptions](podcasting-2.0.md#chapters-in-episode-descriptions) |
| Processing summary | Ends the description with ads removed and the mode used | [Processing summary](podcasting-2.0.md#processing-summary-in-episode-descriptions) |
| Chapter notes | Gives the chapter model free-text guidance per feed | [Chapter notes](configuration.md#chapter-notes) |
| Show-notes chapters | Builds chapters from timestamps in the show notes | [Show-notes chapters](configuration.md#show-notes-chapters) |
| Feed display title and description | Overrides the title and description served to apps | [Feed display title](web-interface.md#feed-display-title) and [description](web-interface.md#feed-display-description) |
| Hide unprocessed | Lists only processed episodes in the served feed | [When episodes appear](feeds-and-usage.md#when-episodes-appear-in-the-feed) |
| Feed keys | Requires a key in feed URLs, globally or per subscriber | [Authenticated feeds](security-and-storage.md#authenticated-feeds-optional) |

## Processing queue and scheduling

| Feature | What it does | Where |
|---|---|---|
| Processing queue | Runs episodes one at a time by default, in priority order | [Processing queue](how-it-works.md#processing-queue) |
| Queue priority | Orders feeds High, Normal, or Low with automatic boosts | [Queue priority](configuration.md#queue-priority) |
| Processing order | Runs a feed's episodes oldest first, newest first, or as queued; per-feed override | [Processing order](configuration.md#processing-order) |
| Light lane | Runs pass-through and recut jobs alongside a full run | [Processing queue](how-it-works.md#processing-queue) |
| Streaming of unprocessed episodes | Sends cut audio to a podcast app as it becomes ready rather than an HTTP 503; off by default, with a global setting and a per-feed override (`streamJitOverride`) | [Streaming JIT](configuration.md#streaming-jit) |
| Stream follow-up | Queues a normal run after a stream ends, or keeps the streamed audio when **Full process after a stream** is disabled | [Streaming JIT](how-it-works.md#streaming-jit) |
| Bulk queue priority | Sets the priority of up to 500 queued episodes in a single API call | [API](api-and-webhooks.md#api) |
| Offline queue | Holds episodes while a self-hosted endpoint is down | [Offline queue](configuration.md#offline-queue) |
| Rate-limit hold | Pauses the queue while the provider reports a reset time | [Rate-limit hold](configuration.md#rate-limit-hold) |
| Provider admission controls | Caps daily provider spend and concurrent reservations | [Provider admission controls](security-and-storage.md#provider-admission-controls) |
| Processing schedule | Starts new runs only within a weekly window | [Processing schedule](configuration.md#processing-schedule) |
| Live processing status | Shows progress and hold reasons in the status bar | [Real-time status](how-it-works.md#real-time-processing-status) |

## LLM providers and failover

| Feature | What it does | Where |
|---|---|---|
| Anthropic | Hosted Claude models; requires an Anthropic API key | [Anthropic](llm-providers.md#using-anthropic-directly) |
| Claude Code wrapper | Runs on a Claude Max subscription rather than API credits | [Claude Code wrapper](llm-providers.md#using-claude-code-wrapper-max-subscription) |
| Ollama | Local models need no key or API cost; Ollama Cloud requires a key | [Ollama](llm-providers.md#using-ollama-local-or-cloud) |
| Ollama on a CPU | Starting values for context, windows, and parallelism on a host without a GPU | [Running Ollama on a CPU](llm-providers.md#running-ollama-on-a-cpu) |
| OpenRouter | One OpenRouter key reaches 200+ hosted models, including Claude and GPT | [OpenRouter](llm-providers.md#using-openrouter) |
| LLMTR | Prepaid OpenAI Compatible API for many models with one key | [LLMTR](llm-providers.md#using-llmtr) |
| System One | Uses TypeSafe and compatible providers for detection | [System One](system-one.md#providers-and-credentials) |
| Per-stage providers | Assigns a provider to each pipeline stage | [Per-stage providers](llm-providers.md#per-stage-providers) |
| Provider B routing | Splits work across two providers | [Provider B](configuration.md#provider-b) |
| Failover | Switches to a standby provider or transcriber when one is down | [Failover](failover.md#what-failover-is) |
| Provider timeouts and retries | Sets timeout and retry limits per provider | [Timeouts and retries](configuration.md#per-provider-timeout-and-retries) |
| JSON schema response format | Requests structured output where the endpoint supports it | [JSON schema](configuration.md#json-schema-response-format) |
| Model pricing | Prices calls from built-in or custom model prices | [LLM pricing](llm-providers.md#llm-pricing) |
| LLM cost ledger | Records the cost of every call | [LLM cost ledger](web-interface.md#llm-cost-ledger) |

## Patterns and AdSieve

| Feature | What it does | Where |
|---|---|---|
| Learned patterns | Turns corrections into patterns scoped to show, network, or global | [Pattern learning](how-it-works.md#pattern-learning) |
| Sponsors | Manages sponsor names, aliases, and linked patterns | [Sponsors and Normalizations](web-interface.md#sponsors-and-normalizations) |
| Pattern Cleanup | Reviews learned patterns on a schedule and suggests fixes | [Pattern Cleanup](pattern-cleanup.md#what-it-does) |
| Automatic pattern fixes | Applies splits and trims to new patterns without approval | [Fix new patterns](pattern-cleanup.md#fix-new-patterns-automatically) |
| Pattern import and export | Moves patterns between instances | [Pattern import and export](security-and-storage.md#pattern-import-export) |
| AdSieve (Beta) | Receives shared ad patterns and can contribute yours | [AdSieve](adsieve.md#what-it-is) |
| AdSieve consent | Sends nothing until you choose receive, contribute, or neither | [Your choice](adsieve.md#your-choice) |
| AdSieve network sponsors | Shows the network's sponsor list and totals | [Network sponsor list](adsieve.md#the-network-sponsor-list-and-totals) |
| AdSieve voting | Upvotes or downvotes received patterns; a downvote disables the pattern here | [Voting](adsieve.md#voting) |
| AdSieve submission | Submits your patterns after a readiness check | [Submitting](adsieve.md#submitting-your-own-patterns) |

## Web interface

| Feature | What it does | Where |
|---|---|---|
| Dashboard | Lists feeds with artwork and per-status counts | [Dashboard views](web-interface.md#dashboard-views) |
| Feed detail tabs | Splits a feed into episodes, settings, ad distribution, and cues | [Feed detail tabs](web-interface.md#feed-detail-tabs) |
| Episode player | Plays processed audio with ad markers | [Episode player](web-interface.md#episode-player) |
| Server-stored preferences | Keeps theme, playback speed, transcript view, dashboard layout, and dismissed notices on the server so they follow you to another browser | [Preferences](web-interface.md#preferences-across-browsers) |
| Search | Finds shows, episodes, transcript text, patterns, and sponsors | [Search index](web-interface.md#search-index) |
| Stats dashboard | Charts ads removed, time saved, and token use | [Stats dashboard](web-interface.md#stats-dashboard) |
| Processing history | Lists processing runs with failure reasons; exports CSV or JSON | [Processing history](web-interface.md#processing-history) |
| Queue page | Shows active jobs, the waiting list, and episode review | [Queue page](web-interface.md#queue-page) |
| Themes | Includes 32 themes with a light and dark toggle | [Themes](web-interface.md#themes) |
| Install as an app | Installs the interface on phones, tablets, and desktops | [Install as an app](web-interface.md#install-as-an-app) |
| What's new dialog | Shows changelog sections after an update | [What's new dialog](web-interface.md#whats-new-dialog) |
| Update checks | Checks daily for a newer Stable or Edge release and fires Update Available | [Update checks](web-interface.md#update-checks) |
| Mac app update notice | Shows a menu bar item and one notification when a newer Mac app release with its DMG is out, offers the download, and prompts before quitting while episodes process | [Updating the Mac app](installation.md#updating-the-mac-app) |
| Date and time format | Sets date format, time format, and first day of the week | [Date and time](web-interface.md#date-and-time) |
| Settings categories | Groups settings into General, AI and transcription, Detection, Output, and Data and security | [Settings categories](web-interface.md#settings-categories) |
| System health | Rolls transcriber, Podping, feed refresh, and failover into a single status badge | [System health](web-interface.md#system-health) |

## Notifications, webhooks and API

| Feature | What it does | Where |
|---|---|---|
| REST API | Exposes every feature under /api/v1 with OpenAPI docs | [API](api-and-webhooks.md#api) |
| Listening progress sync | Stores each playback app's position, played mark, and Up next list so devices share them | [Listening progress](api-and-webhooks.md#listening-progress) |
| Streaming routes | Lists streams and serves the streamed audio | [Streaming JIT routes](api-and-webhooks.md#streaming-jit-routes) |
| Background jobs | Lists the periodic jobs with their last run and runs one on request | [API](api-and-webhooks.md#api) |
| Chapters, VTT transcript, and chapter images | Serves an episode's chapters, VTT transcript, and chapter images over the API | [API](api-and-webhooks.md#api) |
| Episode progress | Returns one episode's stage, percent, and queue position | [API](api-and-webhooks.md#api) |
| API tokens | Authenticates scripts without a signed-in session | [API tokens](api-and-webhooks.md#api-tokens) |
| Webhooks | Posts JSON to a URL on processing events | [Webhooks](api-and-webhooks.md#webhooks) |
| Webhook events | Lists the event types, such as Episode Processed and Episode Failed | [Events](api-and-webhooks.md#events) |
| Payload templates | Customizes webhook payloads with variables | [Template variables](api-and-webhooks.md#template-variables) |
| Request signing | Signs webhook requests so receivers can verify them | [Request signing](api-and-webhooks.md#request-signing) |
| Email notifications | Sends the same events by native email | [Email notifications](api-and-webhooks.md#email-notifications) |
| Download history | Records who downloaded which episode, with optional geo lookup | [Download history](download-history.md#what-is-recorded) |
| Download statistics | Summarizes downloads by day, subscriber key, podcast, and app on the Stats page | [Downloads section](web-interface.md#downloads-section) |
| Configuration import and export | Exports and restores settings and feed configuration | [Configuration import and export](configuration-import-export.md#ui-and-api) |
| Diagnostic export | Downloads log events and episode ratings from the last 1, 6, or 24 hours | [Diagnostic export](web-interface.md#diagnostic-export) |

## Security, backups and data

| Feature | What it does | Where |
|---|---|---|
| First-run setup | Sets the password, feed address, and encryption key in the browser with no `.env`; a setup token is asked for only through a proxy or from a public address | [Quick Start](installation.md#quick-start) |
| Password login | Protects the UI and API with a password | [Security recommendations](security-and-storage.md#security-recommendations) |
| Login lockout | Locks out repeated failed logins by client IP | [Client IP for login lockout](security-and-storage.md#client-ip-for-login-lockout) |
| Remember me | Keeps a browser signed in for 30 days by default | [Security recommendations](security-and-storage.md#security-recommendations) |
| Outbound request safety | Rejects feed-supplied URLs that point to private or cloud-metadata addresses | [Outbound request safety](security-and-storage.md#outbound-request-safety) |
| Outbound request settings | Sets the User-Agent and download log detail | [Outbound requests](configuration.md#outbound-requests) |
| Encrypted provider keys | Encrypts stored provider keys with your master passphrase, or a key generated on a fresh install | [Provider key encryption](security-and-storage.md#provider-key-encryption) |
| Feed address | Saves the public address used in feeds from setup or Settings; the `BASE_URL` variable takes precedence when set | [Quick Start](installation.md#quick-start) |
| Database stats | Shows SQLite journal mode, file sizes, and slow statements, with a passive checkpoint button | [Database stats](web-interface.md#database-stats) |
| Reset all episodes | Deletes processed audio and transcripts; keeps episode rows, history, and patterns | [Reset all episodes](web-interface.md#reset-all-episodes) |
| Scheduled database backups | Writes SQLite snapshots on a cron schedule, or on demand via the API | [Scheduled backups](configuration.md#scheduled-database-backups) |
| Encrypted backup download | Downloads a backup protected by the passphrase or generated key and restores from one | [Restore](security-and-storage.md#restore-and-passphrase-rotation) |
| Local access | Lists the podcast apps that fetch feeds from the device, so MinusPod works on a LAN or VPN address with no public URL | [Local access](security-and-storage.md#local-access) |
| Cloudflare tunnel | Gives remote access without port forwarding via a Compose tunnel profile | [Cloudflare tunnel](DEPLOYMENT.md#cloudflare-tunnel-optional) |
| Culvert (feed relay) | Beta. Gives a server with no inbound access a public feed address via a relay, with a remote address alongside the local one | [Culvert](culvert.md#what-it-is) |
| Feed access setup step | Chooses at first run how podcast apps reach MinusPod: Culvert, your own address, or local network only | [Quick Start](installation.md#quick-start) |
| Remote OPML export | Writes Culvert addresses into the OPML export when Culvert is enabled | [The remote address](culvert.md#the-remote-address) |
| Feed-only port | Serves only feeds, audio, chapters, and artwork on a second port, so a tunnel or port forward cannot reach the UI or API | [Feed-only port](security-and-storage.md#feed-only-port) |

## Deployment and images

| Feature | What it does | Where |
|---|---|---|
| CPU image | Runs on amd64 and arm64 without a GPU | [CPU-only image](installation.md#cpu-only-image-no-gpu) |
| Intel hybrid CPU tuning | Tunes threads for Intel performance and efficiency cores | [Intel hybrid CPU tuning](installation.md#intel-hybrid-cpu-tuning-optional) |
| Sub-path hosting | Serves the UI under a URL prefix | [Sub-path hosting](DEPLOYMENT.md#sub-path-hosting) |
| Health monitoring | Reports database and storage health at /api/v1/health without login | [Health monitoring](DEPLOYMENT.md#health-monitoring) |

---

[< Docs index](README.md) | [Project README](../README.md)
