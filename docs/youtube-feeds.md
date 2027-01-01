# YouTube Feeds

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [What a YouTube feed is](#what-a-youtube-feed-is)
- [What determines the cuts](#what-determines-the-cuts)
- [Enabling the feature](#enabling-the-feature)
- [Adding a playlist or channel](#adding-a-playlist-or-channel)
- [One-offs](#one-offs)
- [How processing works](#how-processing-works)
- [Transcripts and chapters](#transcripts-and-chapters)
- [Shorts and duration filters](#shorts-and-duration-filters)
- [Private and deleted episodes](#private-and-deleted-episodes)
- [SponsorBlock categories](#sponsorblock-categories)
- [Submitting confirmed ads to SponsorBlock](#submitting-confirmed-ads-to-sponsorblock)
- [Voting on SponsorBlock segments](#voting-on-sponsorblock-segments)
- [SponsorBlock statistics](#sponsorblock-statistics)
- [Cookies](#cookies)
- [yt-dlp](#yt-dlp)
- [Per-feed overrides](#per-feed-overrides)
- [OPML export](#opml-export)
- [Licensing](#licensing)
- [Troubleshooting](#troubleshooting)
- [Reference](#reference)

Video walkthrough: adding a show by name, SponsorBlock marks on an episode, the rating, submitting reviewed segments, voting on SponsorBlock segments, the status bar during a SponsorBlock outage, and the settings. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/943177a5-ed27-4e0b-8e12-c0ba15a9e776

## What a YouTube feed is

MinusPod turns a YouTube channel, playlist, or video into a podcast feed. For individual videos from different channels, use [One-offs](#one-offs). MinusPod downloads the audio with yt-dlp, applies your sponsor settings, and serves the episodes over RSS.

YouTube's terms of service restrict downloading. This feature is for personal use with content you are allowed to keep; check the terms before enabling it (Default: off).

## What determines the cuts

Cuts on a YouTube feed come from SponsorBlock, a community database of timestamps for sponsor reads, self-promotion, intros, and similar segments.

- Community marks drive the cuts. By default, MinusPod cuts where SponsorBlock indicates a cut, without prompting the LLM.
- Learned patterns (audio fingerprints and text patterns) always run, even when marks exist. Cuts are the marks plus any validated pattern hits, and MinusPod learns new patterns from the marks it cuts.
- The LLM runs only when an episode has no marks or Pass 1 detection is enabled. To run it once on an episode that has marks, choose **Reprocess with AI** or **Re-detect ads** from the episode's Actions menu. Both force Pass 1 for that run and still cut the marks. Reprocess with AI also skips learned patterns for that run, is the `full` mode in the API, and appears only when an LLM provider is set; otherwise the item reads Full reprocess. Re-detect ads keeps the saved transcript.
- Marks are read until the episode is processed. After the first cut, MinusPod looks them up again until the watch ceiling and recuts for a new segment (see Re-check after the cut). **Reprocess** fetches fresh marks.
- The watch ceiling limits how long MinusPod waits for marks to appear.

Marks are dropped before use when:

- The vote total is negative unless a SponsorBlock moderator locked the mark.
- The category is unknown.
- The end time is not after the start time.

If a mark declares a video duration that differs from the downloaded audio by more than 2 seconds, all marks for that video are ignored.

To reduce this behavior, use any of the following:

| Goal | Setting |
|---|---|
| Stop waiting for marks sooner | Lower **Watch ceiling (days)** in Settings > YouTube (global only) |
| Have the LLM review every episode as well | Enable **Pass 1 detection** for the feed |
| Never run the LLM on an episode with no marks | Disable **LLM fallback** and **Run the LLM pipeline when the watch ceiling passes** (Watch ceiling per feed). An episode with no marks is served as published once the ceiling passes. |
| Skip the wait for marks | Set **SponsorBlock probe attempts** to 0 with the LLM fallback enabled; episodes with no marks at the first check go straight to the LLM |
| Never trust marks for one category | Set that category's segment action to Keep in Settings > Detection > Segment actions, or per feed |

## Enabling the feature

Open Settings > YouTube. To run YouTube feeds without an LLM provider or GPU, see [YouTube only, without transcription or AI](installation.md#youtube-only-without-transcription-or-ai).

1. Turn on **Enable YouTube feeds**. Until this is enabled, the Add feed page offers no YouTube lookup, and the watcher, feed refreshes, artwork lookups, and playback processing do nothing for YouTube feeds.
2. Optionally set a **YouTube Data API key**. Without one, MinusPod resolves sources and lists videos with yt-dlp. With one, it uses the Data API, which is faster and returns exact publish dates. If the key's daily quota runs out, MinusPod falls back to yt-dlp until the quota resets.
3. Choose **Test key** to verify a key. It calls the Data API once against a public channel, via the **Proxy URL** when one is set.

To create a key, enable the YouTube Data API v3 in a Google Cloud project and create an API key restricted to that API. MinusPod sends it in the `X-Goog-Api-Key` header, never in a URL, and stores it encrypted, so saving a key requires secret encryption. The key is write-only: the API reports `apiKeyConfigured` and never returns the value.

Without a key, yt-dlp listings include no episode descriptions and only a date for the publish time. MinusPod fills both from the video's metadata when the episode is downloaded. A background backfill does the same for up to 10 episodes per refresh pass without downloading. With a key, the Data API supplies descriptions at discovery.

## Adding a playlist or channel

On **Add feed**, paste a YouTube link and choose **Look up**. Check the title, artwork, and video count, then choose **Add YouTube feed**. If the podcast directory finds a match, **Or add by RSS feed** lets you subscribe to the publisher's audio.

Typing a show name rather than an address searches YouTube. Matching playlists and channels are listed under the directory results. The search reads the Podcasts tab of up to three channels from the results, and a playlist that tab lists is marked as a podcast and ranks higher. Choosing one opens the same lookup card. Without a Data API key, a search usually takes a few seconds.

Accepted forms:

| Input | Example |
|---|---|
| Playlist URL | `https://www.youtube.com/playlist?list=PLxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx` |
| Any YouTube watch URL that includes a playlist | `https://www.youtube.com/watch?v=VIDEO_ID&list=PLxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx` |
| Bare playlist ID | `PLxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx` (also `UU`, `UULF`, `UUSH`, `UULV`, `OLAK5uy_`, `RD`, `FL` prefixes) |
| Channel URL | `https://www.youtube.com/channel/UCxxxxxxxxxxxxxxxxxxxxxx` |
| Handle | `https://www.youtube.com/@example-channel` or `@example-channel` |
| Single video | `https://www.youtube.com/watch?v=VIDEO_ID`, `https://youtu.be/VIDEO_ID`, or a `/live/` or `/shorts/` URL |
| Legacy names | `https://www.youtube.com/c/example-channel`, `https://www.youtube.com/user/example-channel` |

- For a video, choose **Add to one-offs** or **Create a feed for this video**.
- For a watch link with a playlist, choose **Add this video to one-offs** or **Add playlist feed**.
- A channel feed lists long-form uploads (see [Shorts and duration filters](#shorts-and-duration-filters)).
- Adding a source that already exists is rejected, and the lookup returns the existing feed.
- A private or missing playlist returns "Playlist not found or private".
- The first listing runs in the background after the add request returns, so the new feed page may be empty for a moment. Subsequent listings follow the normal feed refresh schedule.
- The feed author is set from the channel name. Change the author, the explicit flag, and the categories with `PATCH /api/v1/feeds/<slug>`.
- A playlist feed reads the entire playlist and sorts it by publish date. It keeps the latest videos up to the feed's episode limit, so an oldest-first playlist still shows its latest videos. With a Data API key, this costs one quota unit per 50 playlist items on each refresh.
- A channel feed reads the uploads list, which is already newest first, and stops at the limit.

## One-offs

One-offs collects videos from any channel into a single feed at `/one-offs`. MinusPod creates it when you add the first link.

- On **Add feed**, search for a video and choose **Add to one-offs**.
- On **One-offs**, paste a link under **Add a YouTube link** and choose **Add**.

Use a `watch?v=`, `youtu.be/`, `/shorts/`, or `/live/` link. For a live stream, wait until it ends. The video must be available to MinusPod. Add channels and playlists as separate feeds.

- MinusPod schedules each video even if auto-processing is disabled. The processing delay and SponsorBlock settings still apply. Refreshing only rebuilds the feed.
- Adding the same video again keeps the existing episode. If retention removed the audio, MinusPod schedules it again. Copies in other feeds are independent.
- Episodes use the date you added them. The channel appears on the episode row and as the author in podcast apps. To remove it from titles, disable **Prefix titles with the channel name** (`prefixTitlesWithChannel`) on the **YouTube** tab.
- **Hide unprocessed** is on by default. When retention removes the audio, the episode leaves your podcast app. You can still process it on the feed page.
- **Delete** removes the episode, audio, transcript, and markers. If processing is in progress, choose **Delete episode** again once it stops.
- You can change the title, description, and artwork. The address `one-offs` is reserved. The modified OPML export includes the feed. The original export omits it.
- A configuration export saves the feed settings. It omits the videos and their audio.

Scripts can send a JSON object with a `url` field to `POST /api/v1/youtube/one-offs`. A new episode returns HTTP 201. An existing episode returns HTTP 200.

## How processing works

A YouTube episode waits before processing so the SponsorBlock community has time to mark it.

1. **Delay.** The episode waits **Processing delay (minutes)** (Default: 60, range 0 to 1440) minutes from the video's publish time; 0 means as soon as discovered. A video older than the delay is checked on the next watcher pass. Without a Data API key, a listing may include only the upload date, and the delay then counts from midnight UTC on that date.
2. **Probe loop.** MinusPod asks SponsorBlock for marks up to **SponsorBlock probe attempts** times (Default: 6, range 0 to 48), **Probe interval (minutes)** apart (Default: 30, range 5 to 1440). The first attempt that finds marks queues the episode.
   - With **Cut known ads while waiting for SponsorBlock** enabled (Default: on), the first check that finds no marks also processes the episode immediately with saved patterns only (see Early pattern pass).
3. **No marks after the last probe.** If **Fall back to the LLM pipeline when no marks appear** is enabled (Default: on), the episode is queued for the normal LLM pipeline. If it is disabled, the episode enters the watch window and continues to wait.
4. **Watch window.** Every **Watch interval (hours)** (Default: 6, range 1 to 48), MinusPod checks again and queues the episode when marks appear. If none appear by the **Watch ceiling (days)** (Default: 7, range 1 to 60), measured from the publish date, the episode runs through the LLM pipeline. With **Run the LLM pipeline when the watch ceiling passes** disabled (Default: on, per-feed override available), it is served as published with no cuts.
   - A duration mismatch counts as no marks.
   - A lookup that fails in the watcher is retried and never counts as no marks.
   - A lookup that fails during the run at the ceiling still serves the episode as published, and the state line indicates that the lookup failed.
5. **Pass 1 detection.** A per-feed switch (Default: off). When enabled, the LLM detector runs alongside SponsorBlock even when marks exist, and both sets of segments are cut.

A failed SponsorBlock lookup is retried at the state's normal interval, capped at 24 hours. If a queued episode reaches the pipeline and no usable marks remain, or the lookup fails, the run steps aside rather than failing. The episode returns to waiting, and the watcher checks again.

**Early pattern pass.** Without this setting, nothing is downloaded or processed during the SponsorBlock wait, even when saved ad patterns could already cut a repeating sponsor read. With **Cut known ads while waiting for SponsorBlock** enabled (Default: on, global only), the first check after the processing delay that finds no marks processes the episode immediately and publishes it.

- The run uses learned audio fingerprints and text patterns only. It does not run the LLM, the reviewer, or the second pass, and it learns no new patterns. The episode is published even when nothing matched.
- The episode's mode displays as Known ads only, and the state line continues to read as waiting for SponsorBlock. It never presents the early cut as a SponsorBlock result.
- The probes, intervals, watch window, and watch ceiling continue unchanged.
- When a later probe finds marks, the episode is processed again from the saved transcript and retained original with those marks, without the LLM, and the new version replaces the early one. With no retained original, the audio is re-downloaded.
- When the probes run out and **Fall back to the LLM pipeline when no marks appear** is enabled, the LLM run replaces the early version. When no LLM run would happen, or the outcome would be serving the episode as published, the early version remains.
- A deferred or failed later run leaves the early version published and retries from the watch schedule. An early-published episode is never reset to discovered or replaced by an uncut copy.
- The early pass applies to standard-mode feeds only. Pass-through, cue-only, skip-detection, and keep-content feeds, one-offs, play requests, and manual reprocess behave as before. With the setting off, the wait is unchanged.
- A podcast app that downloads the episode as soon as it is published retains the early version, because apps do not re-fetch an episode when a newer version replaces it. Disable the setting if listeners auto-download and you prefer to wait for the full result.

**Re-check after the cut.** SponsorBlock may receive a second segment after the first cut. When **Re-check SponsorBlock after the first cut** is enabled (Default: on), MinusPod looks up a cut episode again every **Watch interval (hours)**. It does so until the **Watch ceiling (days)**, counted from the publish date.

- Each segment ID is acted on once per episode. A new one that passes the usual mark filters is added to the markers, and the episode is recut from the retained original.
- The recut skips download, transcription, and LLM pass, keeps the existing cuts and your corrections, and publishes a new audio version with transcript timing and chapters remapped.
- A segment inside a span you rejected, or already covered by an existing marker, is skipped.
- With no retained original, there is no recut, and new segments are only recorded as seen.
- No lookup runs while the episode is processing, has a recut waiting, or is on a pass-through feed or a feed with auto-process disabled.
- A failed lookup waits for the next interval. A failed recut leaves the episode published as it was.
- Reprocess re-arms the re-check while the episode is within the window. Enabling the setting arms earlier processed episodes still within it.

Channel and playlist feeds use the upload date and the feed's episode limit. Playing an unprocessed episode starts processing. The app retries until the audio is ready. Processed episodes also appear in Recents.

To list only published audio, enable **Hide unprocessed** for the feed or **Only expose processed episodes in feed** globally. See [When episodes appear in the feed](feeds-and-usage.md#when-episodes-appear-in-the-feed).

Manual **Process** or **Reprocess** on a waiting episode, or one already served as published, skips the wait. With no marks yet, it runs the LLM pipeline, even when the watch ceiling setting is disabled. With marks, it uses them like an automatic run.

### Episode states

The episode list and episode page display one of the following lines:

| State | Text in the UI | Meaning |
|---|---|---|
| waiting | `Waiting for SponsorBlock, attempt N of M, next check in 30 min` | Delay or probe loop; the first check has not found marks |
| probing | same text as waiting | A probe is in progress, or marks were found and the episode is queued |
| watching | `Watching SponsorBlock, next check in 6 h` | Probes finished with fallback disabled; checking every watch interval |
| done | `SponsorBlock: N segments` | Processed from SponsorBlock marks; looked up again every watch interval until the watch ceiling, shown as `, next re-check in 6 h`. Reprocess fetches fresh marks |
| exhausted | `SponsorBlock timed out, processed with LLM` | The watch ceiling passed with no marks |
| exhausted, no marks | `No SponsorBlock marks, served unmodified` | The watch ceiling passed with no marks and **Run the LLM pipeline when the watch ceiling passes** is disabled; the audio is served as published. Reprocess runs the LLM pipeline |
| exhausted, lookup failed | `SponsorBlock lookup failed at the watch ceiling, served unmodified` | The same, but the SponsorBlock request itself failed during the run at the ceiling, so the lack of marks was never confirmed. The audio is served as published. Reprocess fetches marks again and, with none, runs the LLM pipeline |
| llm | `No SponsorBlock marks, processed with LLM` | The probe loop found nothing and the LLM fallback ran |
| exhausted, no captions | `No marks and no captions, served unmodified` | No marks and no captions with transcription disabled, after the watch ceiling or a manual reprocess; the audio is served as published |

Three suffixes may follow:
- `, marked whole video as sponsored` when SponsorBlock flags the entire video (see [SponsorBlock categories](#sponsorblock-categories)).
- `, no captions (transcription off)` when the video had no captions and **Transcribe when captions are missing** is disabled.
- `, last check failed` when the most recent lookup errored.

## Transcripts and chapters

- **Captions first.** When **Use YouTube captions as the transcript** is enabled (Default: on, per-feed override), yt-dlp downloads captions in a separate step after the audio. This ensures a caption failure does not affect the audio. The captions become the transcript, and Whisper is skipped. Speaker-change markers (`>>`) and bracketed sound cues such as `[Music]` are removed. A Reprocess with AI (the `full` mode) that you start yourself ignores the captions and transcribes the audio.
  - Language: the feed's language override, else the video's original language, else the global transcription language. Only that language is requested, with the original auto track first and the plain track as a fallback.
  - The episode is transcribed rather than using a track in another language if no track matches. It is also transcribed if the language is unknown and the video has several caption tracks (as an auto-dubbed video does).
- **The same video in two feeds.** When another feed has already processed the video and still retains its original audio, MinusPod copies that audio instead of downloading it again. It also copies that feed's transcript when this feed would have made the same one: the same kind (YouTube captions or transcribed audio) and the same language. Detection, review, cuts, and corrections still run separately for each feed. A Reprocess with AI (the `full` mode) always downloads a new copy.
- **Caption fetch failures.** When the caption download is rate-limited (HTTP 429) or otherwise fails, the run continues as if the video had no captions, and a warning is logged. It transcribes only if **Transcribe when captions are missing** is enabled. [Cookies](#cookies) can help with rate limits.
- **Whisper when none.** With the captions toggle disabled, the normal transcription backend runs. With it enabled and a video that has no captions, the backend (Whisper or Parakeet) runs only if **Transcribe when captions are missing** is enabled. That setting is global (Default: off), with a per-feed override. When it is disabled:
  - With SponsorBlock marks, the cuts come from the marks alone, and the LLM is skipped, even with **pass 1 detection**, because there is no transcript.
  - With no marks, the episode continues to wait and does not fall back to the LLM. Once the watch ceiling passes, or when you reprocess it, it is served unmodified.
- **Verification pass.** On an LLM run, the verification pass transcribes the cut audio again, even when captions were the transcript for pass 1. Disable it with **Verification pass by default** in Settings > AI and transcription > Transcription or the feed's **Verification** select. See [Skipping the verification pass](how-it-works.md#skipping-the-verification-pass).
- **Creator chapters.** yt-dlp embeds the video's chapters in the audio (`--embed-chapters`). MinusPod reuses them and skips the LLM chapter generation call for those episodes.
- **Language of titles and chapters.** MinusPod passes the feed's language (the transcription language override, or the global transcription language) to yt-dlp as `--extractor-args youtube:lang=<code>`. This ensures the episode title, description, and creator chapters appear in that language.
  - English, auto, and languages YouTube does not offer (such as `yue`) pass no language, and yt-dlp keeps each video's original language, falling back to English.
  - Playlist and channel listings are still read in English. The listed title is replaced with the feed-language title when the metadata backfill or the download reads the video. Episodes already processed retain their English title until reprocessed.
  - When your **Extra yt-dlp arguments** already contain `--extractor-args youtube:...`, `lang` is added to them, and any `lang` set there takes precedence.
- **Description timestamps.** Timestamps in the episode description, such as a chapter list, are shifted by the same cuts as the chapters. Clock times, such as 10:00 AM, are left unchanged.
- **Artwork.** A channel feed uses the channel avatar. A playlist feed uses the cover set for the playlist on YouTube, or the latest video's thumbnail when no cover is set. You can upload your own or refresh it from the feed's YouTube tab. Episode thumbnails are cached when an episode is processed and served as per-episode artwork.

## Shorts and duration filters

- Playlist feeds skip videos of 180 seconds or less.
- Channel feeds read the channel's long-form uploads list (`UULF` in place of `UU`), so Shorts never appear. If a channel has no long-form list, which happens when it has only live streams, MinusPod lists its finished live streams instead.
- Enabling **Shorts** (Default: off) for a feed (API: `youtubeIncludeShorts`) includes them. For a channel, it switches to the full uploads list.
- Live and upcoming videos are never listed.

## Private and deleted episodes

Playlist listings hide private and deleted episodes because their downloads fail. Disable **Hide private and deleted episodes** (Default: on; API: `hidePrivate` globally, `ytHidePrivateOverride` per feed) when the cookies file belongs to an account that can watch them. They are then listed as Private episode (or Deleted episode) until that account supplies the real title. The Data API listing never returns these entries.

The feed's normal minimum and maximum episode duration filters still apply on top of this. See [Configuration > Episode duration filters](configuration.md#episode-duration-filters).

## SponsorBlock categories

SponsorBlock categories map to MinusPod segment categories:

| SponsorBlock | MinusPod category |
|---|---|
| sponsor | sponsor |
| selfpromo | self_promo |
| interaction | interaction |
| intro | intro |
| outro | outro |
| preview | recap |

What happens to a mark is determined by the per-category segment action in Settings > Detection > Segment actions, with a per-feed override: Remove, Beep, Keep, or Mark. A SponsorBlock `mute` mark is beeped when its category is set to cut, and left alone when the category is set to keep or mark. The `full` action (the entire video is a sponsored segment) is never cut; it only adds the note shown in the episode state.

When a SponsorBlock lookup fails, the watcher marks the API as down and checks it on every pass until it responds. In the meantime, YouTube episodes waiting on it are held without counting attempts, submissions are refused, and the status bar shows SponsorBlock as unreachable. Other feeds continue to process, and held episodes resume on the next pass once it is back.

## Submitting confirmed ads to SponsorBlock

MinusPod can help you send the ads it cut to SponsorBlock, but only by hand. SponsorBlock's rules forbid automated submissions, so MinusPod never submits automatically: a person reviews each segment and chooses to send it.

Enable **Allow SponsorBlock submissions** (Default: off) in Settings > YouTube and enter your SponsorBlock user ID. The ID is stored encrypted and hidden by default; **Show** reveals it and **Copy** copies it. Each submission has the reputation of that ID, so use an account you are willing to be judged by.

The SponsorBlock browser extension is not required. Choose **Generate** beside the field and MinusPod generates a random ID and stores it. Use **Show** and **Copy** any time to read the stored ID. Pasting it into the extension under Options, Import lets you see your submissions there. Generate works only when no ID is stored, and a generated ID cannot be cleared or replaced. **Clear user ID** applies only to an ID that you pasted. A new ID has no reputation, so its first segments remain hidden from other users until they are upvoted.

On the episode page of a YouTube episode, open the SponsorBlock review. Every box starts unchecked. Each segment has a play button so you can listen to the span before selecting it. Select the segments that you have checked against the video, then choose **Submit**. A request sends at most 20 segments. Submission waits until SponsorBlock has confirmed that the video has no community marks.

A segment is listed when all of these hold:

- The episode belongs to a YouTube feed.
- SponsorBlock had no community marks for the video.
- The segment is a sponsor or self-promotion cut.
- The segment has evidence beyond the LLM, such as a verified span, a reviewer confirmation, a fingerprint or pattern match, or your own confirmation.
- The segment is not held for review.

Each row shows its evidence. A thumbs-up on the episode confirms every cut segment, so they all qualify afterward.

MinusPod records the outcome of each segment on the episode: submitted, duplicate, rejected, rate-limited, or error. Submitted and duplicate segments are shown grayed out and cannot be sent again. A rejected, rate-limited, or failed segment can be sent again. The user ID is never logged.

Read the SponsorBlock guidelines on segment timing and categories before you submit.

## Voting on SponsorBlock segments

MinusPod can vote on the SponsorBlock segments it used to cut an episode. Enable **Allow SponsorBlock votes** (Default: off) in Settings > YouTube and save a SponsorBlock user ID. It is the same ID that submissions use, and **Generate** works the same way. Votes are sent to the SponsorBlock server with that user ID, so SponsorBlock can tie each vote to it.

- **Buttons.** Each SponsorBlock segment in the episode's detected ads has an up and a down button. An upvote is sent immediately. A downvote prompts you to confirm first. A vote that was sent remains marked. A vote that SponsorBlock did not take shows a note, and you can press the button again.
- **Automatic upvotes.** A thumbs-up on the episode upvotes every SponsorBlock segment cut from it, and **Confirm** on a SponsorBlock segment upvotes that segment. The votes go out in the background, so rating or confirming never waits on SponsorBlock, and a failed vote never fails the action. A segment that already has a sent vote, up or down, is skipped. Deselect **Confirm all cuts and dismiss held ones** to rate without voting.
- **No automatic downvotes.** When you reject a SponsorBlock segment, MinusPod offers a downvote and sends nothing unless you press **Downvote**.
- **Never voted on.** MinusPod does not vote on a segment this instance submitted, or on a marker that has no SponsorBlock segment ID.

Each episode records one vote per segment. The record contains the direction, whether it was sent or failed, the HTTP status, the time, and whether it came from a button or an automatic upvote. Sending the same vote again changes nothing. The opposite vote replaces the record. A failed vote is sent again the next time you press the button.

## SponsorBlock statistics

The Stats page includes a SponsorBlock section that uses only data stored on this instance, so it sends nothing to SponsorBlock. It counts episodes with marks, segments cut, the time removed, and segments by category. It also counts episodes waiting for marks, being watched, or given up on, the segments you submitted (accepted and failed), and the votes sent (up, down, and failed). The numbers ignore the date and feed filters at the top of the page.

## Cookies

Some videos require a signed-in session, for example, to pass a bot check or an age gate. Paste a Netscape-format `cookies.txt` into Settings > YouTube > Cookies and choose **Save cookies**.

- Export it from a browser with a cookies.txt extension, preferably from a throwaway account, not one you care about. Automated downloads can get an account restricted.
- Each line requires 7 tab-separated fields. A `# Netscape HTTP Cookie File` header is optional.
- Cookies expire. When downloads start failing with a sign-in error again, export a fresh file.
- **Clear cookies** deletes the file.
- The file is stored on the data volume with mode 0600; only yt-dlp reads it, and its content is never logged.

## yt-dlp

MinusPod keeps yt-dlp current across these layers:

- **Baked floor.** Both images include a pinned yt-dlp (the version in `ytdlp-version.txt`) and the Deno runtime required for YouTube.
- **Data-volume copy.** On first use, MinusPod copies the baked binary to the data volume and runs it. A newer baked version replaces an older copy after an image upgrade. If the copy cannot execute, MinusPod uses the image copy and shows an error under Settings > YouTube.
- **Daily update.** With **Update yt-dlp daily** enabled (Default: on), MinusPod updates the data-volume copy once at startup and then every 24 hours.
- **Update now.** Runs an update immediately; limited to 6 per hour.
- **Outdated extractor.** When a download fails with a message such as "Unable to extract" or "nsig extraction failed", MinusPod runs one update and retries on the next attempt. The update runs at most once per hour and not when automatic yt-dlp updates are disabled. The episode shows the error until then.

Settings > YouTube shows the running version, the version the image ships, and the last check time and error.

**Reset to defaults** at the bottom of Settings > YouTube restores the processing settings, daily update toggle, proxy URL, and extra arguments. The feature switch, Data API key, and cookies file are kept.

**Proxy URL** (API: `proxyUrl`) routes every yt-dlp call and every YouTube Data API request through a proxy. It accepts `http`, `https`, `socks4`, `socks5`, and `socks5h` URLs, for example `socks5h://proxy:1080`, up to 500 characters. The API returns any password in the URL as `***`, and saving that masked value leaves the stored password unchanged. Self-updates ignore it. Set the proxy here, not in the extra arguments, which reject URL values.

**Extra yt-dlp arguments** (API: `ytdlpExtraArgs`) are split like a shell command and added before MinusPod's own options on every yt-dlp call (listings, metadata lookups, caption fetches, downloads). The arguments can be up to 1000 characters long. Self-updates ignore them. MinusPod's options come last, so the output format and paths remain fixed. Example: `--limit-rate 2M`. Use full long option names. These are rejected:

- Abbreviated or bundled short options.
- Options that run or load other programs, change where files are written, read local files, alter the JSON output, or update the binary.
- Options that contain account passwords. Use the cookies file instead.

## Per-feed overrides

The feed page has a **YouTube** tab. Each field inherits the global setting until changed.

| Field | API field | Effect |
|---|---|---|
| LLM fallback | `ytLlmFallbackOverride` | Run the LLM pipeline when no marks appear |
| Watch ceiling | `ytCeilingLlmFallbackOverride` | Run the LLM pipeline when the watch ceiling is exceeded with no marks; off serves the episode as published. No effect when LLM fallback is enabled |
| Pass 1 detection | `ytLlmOnTopOverride` | Run the LLM detector in addition to SponsorBlock marks and cut both |
| Captions | `ytCaptionsOverride` | Use YouTube captions as the transcript |
| Hide private and deleted episodes | `ytHidePrivateOverride` | Hide unavailable entries. One-offs have no playlist to check |
| Transcribe when captions are missing | `ytTranscribeOverride` | Run the transcription backend for videos without captions |
| Delay | `ytProcessDelayMinutesOverride` | Processing delay in minutes |
| Probe attempts | `ytProbeAttemptsOverride` | SponsorBlock lookup attempts |
| Probe interval | `ytProbeIntervalMinutesOverride` | Minutes between attempts |
| Shorts | `youtubeIncludeShorts` | Include videos of 180 seconds or less. Not shown on the one-offs feed |
| Prefix titles with the channel name | `prefixTitlesWithChannel` | One-offs feed only. Write each title as the channel name, a colon, and the video title |

The watch interval and watch ceiling are global only.

The feed page title and description overrides (`titleOverride`, `descriptionOverride`) work on YouTube feeds as well, and a hand-written description survives refreshes.

## OPML export

YouTube feeds are skipped in `mode=original` because the source is not an RSS URL. They are included in `mode=modified` with the MinusPod-served feed URL.

## Licensing

MinusPod is an independent project and is not affiliated with or endorsed by SponsorBlock. SponsorBlock data is licensed under CC BY-NC-SA 4.0. Markers from SponsorBlock are tagged `sponsorblock`. Patterns learned from them receive the source `sponsorblock`, are shown with a SponsorBlock badge, and appear as a Source filter option on the Patterns page. A cut sponsor or self-promotion mark is learned even when no sponsor name is found. In that case, the pattern has no sponsor, uses its category as its name, and Pattern Cleanup can propose the sponsor from its text. Intro, outro, recap, and interaction marks are not learned. A `sponsorblock` pattern is never shared with AdSieve. The readiness check rejects it; it cannot be queued or sent, and the Patterns page offers no Share or vote controls for it. It retains that source through merge, split, promotion, cleanup, and import, and a pattern file export includes it. MinusPod identifies itself to the SponsorBlock API with a `MinusPod/<version>` client name. MinusPod looks up marks using a 4-character hash prefix of the video ID, so the service does not see which video you asked about.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| "Sign in to confirm you're not a bot" | YouTube requires a session. Add cookies from a throwaway account ([Cookies](#cookies)) |
| "No JS runtime" | The Deno binary is missing, usually due to a custom or outdated image. Pull or rebuild the current image |
| `quotaExceeded` | The Data API key hit its daily quota. MinusPod falls back to yt-dlp for listing; wait for the reset or raise the quota |
| "Playlist not found or private" | The playlist ID is incorrect, or the playlist is private |
| "yt-dlp finished without producing an mp3" | ffmpeg failed to convert the download. Check the container log for the ffmpeg error and confirm the image has ffmpeg |
| Downloads worked, then began failing | Cookies went stale, or yt-dlp is outdated. Try **Update now**, then fresh cookies |
| Episode stays in "Waiting for SponsorBlock" | Working as designed. Raise **Watch ceiling** only if you want to wait longer; process it by hand to use the LLM now. To serve such episodes as published rather than running the LLM at the ceiling, disable **LLM fallback** and **Run the LLM pipeline when the watch ceiling passes** |

## Reference

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/settings/youtube` | Global YouTube settings, yt-dlp status, cookie status, and setting bounds |
| `PUT /api/v1/settings/youtube` | Update settings; `apiKey` is write-only and null clears it |
| `POST /api/v1/youtube/preview` | Resolve a URL to a source plus RSS directory matches (20 per minute) |
| `POST /api/v1/youtube/test-key` | Check a Data API key; omit `apiKey` to test the stored one (10 per minute) |
| `POST /api/v1/youtube/cookies` | Save a Netscape cookies file |
| `DELETE /api/v1/youtube/cookies` | Remove the cookies file |
| `POST /api/v1/youtube/ytdlp/update` | Update yt-dlp now (6 per hour) |
| `POST /api/v1/feeds` | With `feedType: "youtube"`, `sourceKind`, `sourceId`, and `title`, create a feed |

Episode responses on a YouTube feed include a `sponsorBlock` object with the state, attempt count, next check time, segment count, note, last error, submissions, and the recorded `votes`. The episode detail includes `voteAllowed` and `voteBlockReason`, and each SponsorBlock marker includes `sbVote` and a boolean `sbOwn` (this instance submitted the segment). The settings are listed in [Configuration > YouTube](configuration.md#youtube). The full schema is in [`openapi.yaml`](../openapi.yaml).

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
