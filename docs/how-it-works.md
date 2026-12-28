# How It Works & Detection Pipeline

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [How It Works](#how-it-works)
- [Advanced Features (Quick Reference)](#advanced-features-quick-reference)

One episode across every pipeline stage, the learning loop, and what happens when a stage fails. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/834f0a42-93ae-4e44-82ba-b0dc920e7039

## How It Works

1. **Transcription** - Audio is converted to text with timestamps using faster-whisper or Parakeet (local, GPU or CPU), or via a remote OpenAI-compatible API.
2. **Ad Detection** - An LLM analyzes the transcript to identify ad segments, with an automatic verification pass. When the provider is set to None, learned patterns and audio fingerprints handle this instead; see [Running without an LLM](llm-providers.md#running-without-an-llm).
3. **Audio Processing** - FFmpeg removes detected ads and inserts short audio markers.
4. **Serving** - Flask serves modified RSS feeds and processed audio files.

Processing occurs on demand when you play an episode, or automatically when new episodes appear. Each episode is processed once, and the output is stored on disk and served directly afterward. Processing time depends on episode length, hardware, and the chosen models.

## Advanced Features (Quick Reference)

| Feature | Description | Enable In |
|---------|-------------|-----------|
| **Verification Pass** | Post-cut re-detection catches missed ads by re-transcribing processed audio | Automatic, per-feed opt-out |
| **Audio Enforcement** | Volume and transition signals programmatically validate and extend ad detections | Automatic |
| **Pattern Learning** | System learns from corrections; patterns promote from podcast to network to global scope | Automatic |
| **Confidence Thresholds** | >= the minimum cut confidence (Default: 80%): cut; 30% up to that minimum: left in the audio; <30%: rejected | Automatic |
| **Keep Content Only** | Inverted detection: the model marks show content and the rest is removed, guarded by safety gates | Feed page > Feed Settings > Processing mode |
| **Skip Ad Detection** | Transcripts and chapters only; no detection LLM calls, no ads cut | Feed page > Feed Settings > Processing mode |
| **Detect Only** | Ads are detected as in standard mode but not cut; the original audio is served | Feed page > Feed Settings > Processing mode |
| **Skip verification pass** | First pass still detects and cuts; the post-cut second sweep does not run | Settings > AI and transcription > Transcription > Verification pass by default, or Feed page > Feed settings > Advanced > Verification |
| **Transcript Diff** | Diffs the Whisper transcript against the publisher's ad-free transcript; gaps corroborate or hold, never auto-cut | Automatic, per-feed opt-out |
| **Streaming JIT** | A request for an unprocessed episode holds the requesting HTTP session open and sends cut (processed, ad-free) audio as it becomes ready; off by default | `STREAM_JIT_ENABLED=true` |

See the detailed sections below for configuration and usage.

### Streaming JIT

When streaming is enabled (`STREAM_JIT_ENABLED=true`, off by default), a request for an unprocessed episode does not return 503. If processing is not paused and a stream slot is free, MinusPod queues the episode on the stream lane and holds the request open. If no slot is available, or for a Culvert relay request, the normal 503 and queue apply.

The stream run downloads the original and processes it in chunks (60 seconds by default, the first 30). It transcribes each chunk, detects ads with the LLM, and encodes the cut audio into a preview file that the held response tails. Chunks are processed with a lookahead of up to 60 seconds, so a cut that crosses a chunk edge is decided before its audio is sent.

The run remains at most 600 seconds ahead of the furthest listener. That far ahead, the stream waits and costs no work, and a listener who gets within 300 seconds of the end of the audio wakes it. A stream with no listener for 120 seconds is settled: the run stops and the episode goes to the normal queue, unless **Full process after a stream** is disabled (see below).

A download that sends no data for 30 seconds before any audio arrives ends the stream. The request receives the normal 503, and the episode goes into the normal queue. After the first chunk, the limit is 300 seconds.

When all chunks are complete, or the stream stops, the episode status is `streamed` and a normal run is queued. The preview remains playable unless the stream failed or was canceled, in which case its files are removed. That run runs the full pipeline, and its audio replaces the preview. With **Full process after a stream** disabled (`STREAM_FOLLOWUP_ENABLED=false`, or the feed's override), a stream that finishes or stops because listeners left queues no normal run. The preview remains the episode until you process it by hand or it expires. A preview that stopped early resumes when a listener returns, and receives a normal run if it can no longer resume. A stream that fails, or whose audio does not match the declared size, still receives the normal run. The preview skips audio fingerprints, text patterns, the ad validator, and the reviewer. It also skips loudness leveling, the verification pass, chapters, and Podcasting 2.0 assets. Its ads are provisional, and corrections are locked until the normal run finishes. Preview files for an episode that finished normal processing are removed after 48 hours.

### Verification Pass

After the first pass detects and removes ads, a verification pipeline runs on the processed audio unless verification is skipped for the feed (see [Skipping the verification pass](#skipping-the-verification-pass)):

1. **Re-transcribe** - The processed audio is re-transcribed using the active transcription backend.
2. **Audio Analysis** - Volume analysis and transition detection run on the processed audio.
3. **LLM Detection** - A "what doesn't belong" prompt detects any remaining ad content.
4. **Audio Enforcement** - Programmatic signal matching validates and extends detections.
5. **Re-cut** - If missed ads are found, the pass 1 output is re-cut directly.

Each detected ad shows a badge that indicates which stage found it:
- **First Pass** (blue) - Found during first-pass detection
- **Audio Enforced** (orange) - Found by programmatic audio signal matching
- **Verification** (purple) - Found by the post-cut verification pass

The verification model can be set separately from the first-pass model in Settings.

A pass-2 detection that overlaps an already-accepted ad is folded into the recut at step 5. A **standalone miss** (one that overlaps no pass-1 marker) goes through a separate confidence gate:

- Above the autocut floor (Settings > Detection > Ad detection, off by default): cuts automatically, the same as any other gated cut.
- Otherwise, once it clears the hold floor (default 0.60): holds for review with hold reason `verification_miss`, shown as a "Verification catch" chip in [Held for Review](#held-for-review).
- Below the hold floor: dropped, with a log line naming what was dropped and why.

A pass-2 finding that falls on a span that pass 1 deliberately kept under your segment-action map is never cut. It is dropped. Older episodes can still show a "Verification kept conflict" hold from the earlier rule.

See [Configuration > Detection Tuning](configuration.md#detection-tuning) for both floors.

### Sliding Window Processing

For long episodes, transcripts are processed in overlapping windows:

- **Window Size** - the amount of transcript each detection request covers (default 10 minutes)
- **Overlap** - trailing overlap between windows to prevent ads at boundaries from being missed (default 3 minutes)
- **Deduplication** - ads detected in multiple windows are automatically merged

At the defaults, a 60-minute episode is processed as 9 overlapping windows. See [detection window geometry](configuration.md#detection-window-geometry) for the ranges and when to lower them.

### Processing Queue

Processing admission protects memory and provider capacity:

- By default, one episode processes at a time. A remote Whisper pool can increase the limit.
- Pass-through runs and standalone recuts use a separate light lane. They require no transcription or AI call, so they never wait behind a full job or hold one up. The light lane runs one job at a time because a recut re-encodes audio with ffmpeg. With the defaults, one full job and one light job can run together. Light jobs keep the same run lease, history, status, and cancel behavior as any other run. A YouTube feed's pass-through is determined during the run, so it remains in the main lane.
- Within an episode, chunk preparation overlaps transcription: ffmpeg cuts and normalizes upcoming chunks while the GPU transcribes the current one (see [Chunked transcription](transcription.md#chunked-transcription)).
- Processing runs in the background, so the UI remains responsive.
- Each run has an immutable ID, owner process identity, and heartbeat in SQLite. Only the owner can publish results, update status, or release its slot.
- A dead owner is recovered at startup or before new work is admitted. Its episode and queue row return to pending without a retry penalty.
- An optional [processing schedule](configuration.md#processing-schedule) limits new starts to a weekly window. Outside this window, queued episodes wait; runs already started finish.
- The Queue page shows the active episode and the waiting queue in claim order, and can cancel any of them.
When you request an episode that needs processing (for which episodes a feed lists before processing, see [When episodes appear in the feed](feeds-and-usage.md#when-episodes-appear-in-the-feed)):
1. If nothing is processing in its lane, it starts in the background; if its lane is full, it does not. Either way, it returns HTTP 503 with `Retry-After: 30`.
2. If the queue is busy and the episode is queued behind another, it returns HTTP 503 with `Retry-After: 60`.
3. Once processed, subsequent requests serve the stored file directly from disk.

A pass-through episode is handled differently. The first GET without a byte range, when the upstream audio is an MP3 with a known length, is streamed while MinusPod downloads and saves it. A byte-range request, a second listener during the download, non-MP3 audio, and feeds that require approval still receive the 503 above. See [Workflows](workflows.md).

HEAD requests (sent by podcast apps like Pocket Casts during feed refreshes) proxy headers from the upstream audio source without triggering processing, so feed refreshes cannot flood the queue.

Cancellation is stored in SQLite, so any gunicorn worker can request it. The owner checks for cancellation between steps and before publishing. The API returns HTTP 202 if the owner is still stopping after 2 seconds. Feed and episode deletion use the same ownership checks, and an older run cannot publish over a successor.

Separately, MinusPod polls each feed's upstream RSS (default every 15 minutes, configurable between 5 and 1440 minutes) to discover new episodes. An opt-in Podping listener can refresh a feed ahead of the next poll. See [Configuration > Feed Refresh and Podping](configuration.md#feed-refresh-and-podping) and [Podcasting 2.0 > Podping](podcasting-2.0.md#podping).

### Post-Detection Validation

After ad detection, a validation layer reviews each detection before audio processing:

- **Duration checks** - Rejects ads outside configurable duration limits
- **Confidence thresholds** - Rejects very low-confidence detections; cuts only ads above the minimum confidence threshold (adjustable in Settings)
- **Position heuristics** - Boosts confidence for typical ad positions (pre-roll, mid-roll, post-roll)
- **Transcript verification** - Checks for sponsor names and ad signals in the transcript
- **Auto-correction** - Merges ads with tiny gaps and clamps boundaries to the valid range

Ads are classified as:
- **ACCEPT** - High confidence, removed from audio
- **REVIEW** - Below the minimum cut confidence: left in the audio and listed under Not cut. A detection blocked by a hold rule is also marked REVIEW and [held for review](#held-for-review)
- **REJECT** - Too short or long, low confidence, or missing ad signals; kept in audio

Rejected ads appear in a separate "Rejected Detections" section in the UI so you can verify the validator's decisions.

#### Held for Review

A fourth outcome is **held for review**. An ad is held when one of the following rules blocks the automatic cut:

- **Max ad duration** - per-feed rule, off by default (feed settings page). The detection exceeds the feed's cap, even if the model was highly confident.
- **Cue gating** - per-feed rule, off by default. The feed has cue-gated approval enabled, and the detection has no audio-cue evidence. Manual markers are exempt from cue gating (the duration cap still applies to them). On cue-gated feeds, verification-pass (pass 2) proposals are always held because they cannot have cue evidence.
- **Standalone verification-pass miss** - global tunable (Settings > Detection > Ad detection, default 0.60 confidence). A pass-2 detection that overlaps no pass-1 marker clears the verification-miss hold floor but not the (off-by-default) autocut floor. Shown with a "Verification catch" chip. See [Verification Pass](#verification-pass).
- **No splice evidence** - global rule with a per-feed override. A cut of 60 seconds or more from the detector or a learned pattern is held unless the audio shows an edit point near one of its edges. Any of the following counts as an edit point there:
  - a DAI transition pair
  - an ad-break cue template
  - a volume step of 12 dB or more
  - a splice event
  - an overlapping differential region

  Intro and outro cues never count. The rule applies only after the feed's splice calibration shows `calibrated`, which requires five episodes of stored history. An ad recorded separately and edited in leaves an edit point. A spoken segment delivered straight through in a single take does not, so a feed whose ads are never joined in has every long cut held. Disable the check for that feed on its settings page. See [Splice check](configuration.md#splice-check).
- **Uncorroborated cross-fetch differential region** - global tunable. The two fetches differ measurably, but no other stage, overlap, or matched audio cue supports the region as an ad. See [Cross-Fetch Differential](#cross-fetch-differential).
- **Uncorroborated transcript differential gap** - global tunable, per-feed override. A block of speech is missing from the publisher's transcript, but no other stage supports the region as an ad. See [Transcript Differential](#transcript-differential).
- **Unverified pattern bounds** - A text pattern matches only an ad's opening or closing line and has no stored ad length, so the span is limited to that line. If the span is less than 7 seconds and at or above the cut threshold, it is held, and the Ad Reviewer looks for the other end. A reviewed span of 7 seconds or more is cut, and a match below the cut threshold is rejected.
- **Large share of episode** - global tunable, off with 0. Cuts with no supporting evidence are held when, together, they would remove more of the episode than the cut share limit. Cuts supported by a confirmation, a description chapter trim, SponsorBlock, a pattern, fingerprint, or cue match, or cross-fetch evidence are not counted or held. See [Cut share limit](configuration.md#cut-share-limit).
- **Reviewer boundary conflict** - a reviewer proposed moving inside protected evidence from a merged candidate. The original span remains in the audio, and the proposed boundaries appear for manual review.
- **Other reviewer holds** - the Ad Reviewer leaves the cut for you when it cannot settle it. "Reviewer contradiction": its reasoning conflicts with the detected boundaries. "Reviewer reject conflict": it rejected a span that has measured evidence or a confirmed sponsor. "Unverified bounds": it could not verify both edges, and nothing else supports them. "Reviewer unavailable": the review call failed, and nothing else supports the bounds. A recut preserves these holds.
- **Uncorroborated tail** - a gap-based marker within the last seconds of the episode has no audio evidence or transcript corroboration behind it.
- **No ad language in transcript** - an LLM span with no category, or one flagged only for its audio, contains no sponsor, link, promo code, or ad phrase.
- **Whisper repetition loop** - the span lies mostly within a run of repeated transcript text, so the transcript cannot show whether it is an ad.
- **VAD extension limit** - an extension into untranscribed audio is larger than the automatic adjacency limit. A gap that re-transcription found empty of speech, usually music, is not merged into an adjacent ad unless **Cut speech-free gaps next to ads** is enabled; see [VAD Gap Detector](configuration.md#vad-gap-detector-advanced).
- **Unproven cue and Low-confidence cue** - the per-feed Cue-only safety policy for cue-only feeds. A cut from a cue template that has not yet matched a paired cue in 3 episodes is held. Under Auto-cut at high confidence, a cut scoring below 0.90 is held. See [Audio Cue Detection](audio-cues.md#cue-only-preset).
- **Audio changed since confirm** - you confirmed an ad against an earlier download, and the episode audio has since changed length, so the saved timestamps no longer apply.

Held ads remain in the audio, and the episode publishes with them intact. Each such episode fires the Episode Pending Review notification event. Confirming the last held ad re-cuts via the Recut Audio mode (no LLM re-run) when the original audio is retained. Earlier confirms wait for Apply N confirmed and recut. If no ad is left, the audio remains unchanged. The buttons and the "N held" chip are described in [Web Interface > Held for Review](web-interface.md#held-for-review).

The API returns held ads as `pendingReviewMarkers` in the episode detail response; episode entries include a `pendingReviewCount` (see `openapi.yaml`).

### Partial Detection

If the first-pass LLM call fails with a transient, non-auth error but pattern matching and cross-fetch differential evidence have already produced cuts, the episode publishes with those cuts alone.

- The episode page shows an amber "Partial detection" badge (hover for the reason) and a warning banner with a **Re-run detection** button.
- One automatic low-priority re-detect is queued. It runs once and does not re-queue itself if it degrades again.
- Verification (pass 2) still runs afterward when the feed's settings call for it.
- The API exposes this as `partialDetection` in the episode detail response, with the failure reason and the window counts (`windowsFailed`/`windowsTotal`) from the run that produced the served audio.

An episode fails normally, without partial results, when pattern and cross-fetch evidence produces no cuts at all, or the failure is auth-related (invalid key, forbidden, unauthorized).

### Pattern Learning

When an ad is detected and validated, text patterns are extracted and stored for future matching.

**Pattern Hierarchy:**
- **Global Patterns** - Match across all podcasts (e.g., common sponsors like Squarespace, BetterHelp)
- **Network Patterns** - Match within a podcast network (TWiT, Relay FM, Gimlet, etc.)
- **Podcast Patterns** - Match only for a specific podcast

New episodes are checked against known patterns before the LLM is called. Patterns with high confirmation counts and low false-positive rates match with high confidence.

**Pattern Sources:**
- **Audio Fingerprinting** - Identifies DAI-inserted ads using Chromaprint acoustic fingerprints
- **Text Pattern Matching** - Uses TF-IDF similarity and fuzzy matching against learned patterns
- **LLM Analysis** - Falls back to AI analysis for uncovered segments

**Fingerprint matching limits:**
A fingerprint match is measured at a single alignment. If the audio stops agreeing for longer than the gap tolerance, the match is split, and each piece must pass the coverage and evidence checks individually. A short dropout within an ad is bridged. An ad with a longer damaged stretch is found as shorter pieces or not at all. When two stored ads overlap in an episode, the stronger match takes the overlap (a full match beats a partial one when it covers at least half of it). The other match retains the rest if that is at least the minimum ad length. Measured limits:
- On heavily compressed audio, a match edge can stop a few seconds before the ad's real edge. It is not stretched to a nearby LLM edge, because that would bring back cuts that run into show audio. Leaving a little ad in is the safer mistake.
- When only part of a stored ad is in the episode, a match edge rarely runs into show audio, and then only by a few seconds. This was rare in synthetic tests.
- When an ad and the show share a music bed or other steady audio, the ad's pattern can also match show audio elsewhere. A match must agree clearly better than the same stretch shifted a few seconds either way. Even so, a false cut of this kind was seen in a small share of synthetic test ad breaks.
- A pattern taken from near-uniform audio can be stored and then missed. In synthetic tests, a few stored patterns were not found in a copy with some bits flipped.
- A false match on unrelated audio is rare in synthetic tests. A real library has not yet been measured.
- The match strictness setting starts at 0.65. Increasing it to about 0.70 changes little.

**Defined vs. Auto-Learned Patterns:**
Patterns come in two trust tiers. A pattern is **defined** when a person created it (manual "create", confirm, or adjust) or it is an AdSieve pattern. A pattern the system learned from a detection is **auto-learned**.

- A defined pattern's match whose category resolves to Keep or Mark under [Segment Categories](#segment-categories) below follows the feed's **Known ad patterns** override instead. By default, that cuts it, and so does the late keep safety net. The override can also beep it, mark it, keep it, or leave the category's action in place; see [Configuration > Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark).
- An auto-learned pattern respects segment actions for its category and can be kept or beeped like any other detection.
- Real evidence includes a fingerprint match, a sponsor text pattern, a sponsor with an active pattern, a confirmation, or a reviewer verdict. A remove-category marker with real evidence owns any audio it shares with a keep-category marker. The keep is trimmed around it. A verification catch for a known sponsor is not dropped for sitting within a kept span.
- When a defined pattern's match overlaps an auto-learned one, the defined pattern owns the merged span, and the absorbed pattern retains credit for its own matches. The pass-1 sponsor hint sent to the detection LLM includes a category and opening snippet for defined patterns, and only a name for auto-learned ones.

Learning a near-identical match updates the existing pattern rather than inserting a duplicate.

With **Fix new patterns automatically** enabled in Pattern Cleanup, a pattern learned
while an episode is processed is reviewed in the background afterward, and a
split or a text-only trim is applied without approval. See
[Pattern Cleanup](pattern-cleanup.md#fix-new-patterns-automatically).

**User Corrections:**
In the ad editor, you can confirm, reject, or adjust detected ads:
- **Confirm** - Creates or updates patterns in the database, incrementing the confirmation count
- **Adjust Boundaries** - Corrects an ad's start and end times; also creates patterns from the adjusted boundaries (like Confirm), so the learned pattern text and duration match the corrected range
- **Mark as Not Ad** - Flags it as a false positive and stores the transcript text. Similar text is automatically excluded in future episodes of the same podcast using TF-IDF similarity matching (cross-episode false-positive learning)

Confirm and Adjust learn a new pattern from the episode's word-timed transcript. The transcript is clipped word by word to the span and split at the marker's merged reads, DAI cuts, and brand handoffs. Each piece is gated.

- An edge segment without word times (YouTube captions, a whisper API that returns none) is learned as a whole, but the pattern's times, duration, and fingerprint remain within the span you confirmed. Automatic learning drops such a segment.
- An episode without stored segments learns from its timestamped transcript text as one pattern. Text containing several ads is declined because it cannot be split without timing.
- An episode without a stored transcript learns nothing, though the correction is still recorded.
- A Confirm whose text matches a disabled pattern (turned off, or merged or split by cleanup) does not bring it back as an active copy.
- The manual "create" flow splits text containing several ad-transition phrases (for example, two sponsors read back to back) into one pattern per sponsor.

**Pattern Management:**
Access the Patterns page from the navigation bar to:
- View all patterns with their scope, sponsor, and statistics
- Filter by scope (Global, Network, Podcast) or search by sponsor name
- Toggle patterns as active or inactive
- View confirmation and false-positive counts
- Split a pattern that already covers multiple sponsors into one pattern per sponsor from its detail view

### Audio fingerprints

An audio fingerprint is a Chromaprint signature of a known ad. It lives alongside the pattern's text and finds the same ad in a new episode by sound alone, with no transcript and no LLM call. This is the main detector when the LLM provider is [None](llm-providers.md#running-without-an-llm).

**Where a fingerprint comes from.** A fingerprint is stored when a person or a trusted detector sets an ad's edges. It is stored only on episodes whose original audio is still retained (the global or per-feed "Keep original audio" setting), as follows:

| Source | Result |
|--------|--------|
| LLM or SponsorBlock detection that creates a pattern | A fingerprint of the detected span |
| Add ad in the ad editor | A fingerprint of the marked span, one per sponsor if the text splits |
| Split of a pattern, by hand or in Pattern Cleanup | Each new pattern receives a fingerprint of its own span from the original's source episode |
| Trim in Pattern Cleanup | The fingerprint is rebuilt from the trimmed text's span |
| Confirm | A fingerprint, only if the pattern has none |
| Adjust | The fingerprint is rebuilt from the new edges |
| Add audio to pattern, on a text-pattern detection | A fingerprint of the detection's span as shown |
| AdSieve or imported pattern | None until one of the rows above adds it |

Storing is best effort. The pattern or correction is saved either way. The response indicates whether audio was stored. If not, it explains why (no retained original, span shorter than the minimum ad length, too little distinctive audio to ever match, an existing fingerprint, or a failure). After you delete a pattern's audio, the automatic rows above do not recreate it. Adjust and Add audio to pattern do.

**How a match is measured.** For each active fingerprint in scope, the matcher finds where it aligns with the episode and measures the entire run of agreeing audio. The match reports its measured start and end, similarity (how closely the audio agrees, 0 to 100%), and coverage (the share of the stored ad that was found). It counts only when similarity and coverage meet their settings and sufficient close agreement supports it.

- A run with at least 20 seconds of matching evidence also counts as a partial match below the coverage setting, and only the matched portion is cut. Plain or repetitive audio counts as less evidence than its length.
- Ads air in groups, so a stored fingerprint often includes two or three ads from one break, while another episode may air only one. A match ends where the learned span ended.
- A full match of an active pattern you created for an intro, outro, or recap skips the ad reviewer, which judges only whether a span is an ad. Partial matches, ad categories, learned or AdSieve patterns, and markers merged with an ad are still reviewed.
- Short shared openings, such as a tagline or a disclaimer, remain under 20 seconds and are subject to the coverage setting.
- A very short or low-detail fingerprint that could not pass these checks is rejected when stored, since unrelated audio can align for a few seconds.
- The marker spans the measured edges, not the stored length.

**Scope.** Audio follows the pattern's scope exactly as text does: a podcast pattern matches only that podcast. A network pattern matches only podcasts on that network (using the feed's network override when set). A global pattern matches everywhere. Matches to an older version made outside a pattern's scope are flagged in its history, so you can widen the scope on purpose.

**Controls on a pattern.** Open a pattern on the Patterns page and use its Audio tab:

- **Audio on or off.** Stops or resumes matching for the fingerprint. Text matching and the pattern's active state are unaffected. Disabling the entire pattern still silences both.
- **Play.** Plays the source audio. It requires a retained original of the episode the fingerprint was built from or of a recent match. When none is left, the section shows "Source audio expired". The fingerprint continues matching and becomes playable again after its next match.
- **Edit edges.** Opens the latest retained, non-rejected match in scope, or the recorded origin if no match qualifies, with that span as the only region. Moving the edges and saving rebuilds the fingerprint. The episode's own markers and cuts are not changed.
- **Delete audio.** Removes the fingerprint and its match history while keeping the pattern.
- **Add audio to pattern.** For a pattern with no fingerprint whose marker still has a retained original, builds one from that marker.
- **Recent matches.** Each match shows its episode, position, similarity, how much of the ad it covered, and whether only audio found it. **Not this ad** on a row sends the existing reject correction for that episode and marks the match, so it stops counting toward the pattern's matches and mean similarity. A reject alone does not disable audio.

If you increase the minimum coverage setting so far that a stored fingerprint could no longer match, the section shows "This audio cannot match under the current settings".

The Patterns table has an Audio column ("91% match", "Audio off", "No source audio", "No matches", or "No audio"). The Stats page has an Audio matching section (patterns with audio, audio matches, found by audio only, marked Not this ad). The settings are under Settings > Detection > Audio fingerprinting, described in [Configuration](configuration.md#audio-fingerprinting).

- Merging retains the keeper's fingerprint and history and removes those of the folded patterns.
- Deduplication can move a duplicate's fingerprint and history to an active keeper that has no fingerprint and has not had its audio deleted.
- Deleting a pattern removes its fingerprint and history. Deleting a feed removes its patterns and the match rows for its episodes.

"Found by audio only" means no other detection stage contributed to that marker. Match history is written from an episode's final markers, so an ad the validator rejected is not a match. Reprocessing replaces an episode's rows and retains those marked Not this ad. A match row is deleted with its episode, so a pattern's match count, mean similarity, and last match reflect only episodes that still exist. An episode whose audio merely expired retains its rows.

The routes behind all of this are listed in [API and Webhooks](api-and-webhooks.md).

### Real-Time Processing Status

A global status bar polls `GET /api/v1/status` every 2 seconds and backs off to 30 seconds after failures. Any gunicorn worker can respond to it. The finite 30-second SSE route remains for compatible clients. The bar shows active jobs, stage, progress, queue depth, provider holds, offline waits, and the processing schedule when it is holding queued episodes.

### Chapter Generation

When enabled (Settings > Transcripts and chapters > Generate chapters, enabled by default), MinusPod writes Podcasting 2.0 chapters for each episode after the ads are cut. The feed's chapter mode (Feed Settings > Chapters) determines how:

- **Auto** (default): preserves surviving ID3 publisher chapters, including a single chapter, and checks feed-provided chapter JSON before falling back to generation.
- **Always generate**: produces AI chapters regardless.
- **Off**: writes no chapters for episodes processed after the switch.

On the generate path, an LLM finds topic transitions in the transcript and anchors them to any timestamps the show lists in its description. It also titles each chapter and keeps chapters at least three minutes apart.

When the description has timestamps, the chapters LLM reads it once and lists the parts the show gives start times for, with a short title for each.

- Clock times, dates, release times, and sponsor lines are omitted, and any time not in the notes is dropped. It does not matter whether times appear on lines of their own or within a sentence, or whether minutes exceed 99.
- Without an LLM, or when the call fails, pattern rules still read a list with one time at the start of each line, such as `12:34 Topic`. They skip clock times and sponsor lines and require the first time to be within ten minutes.
- When at least three parts are listed, each at least a minute after the previous one, they become the chapters.
- The listed times refer to the original audio, so each is first shifted by the cuts (the same shift the served description receives). The LLM then moves it to where the topic starts in the transcript, within five minutes of the shifted time.
- The LLM also adds chapters at least three minutes from the listed ones. A subtopic inside a listed chapter receives a title like `Interview: subtopic`, and a segment the notes omit receives a plain title.
- An Intro chapter covers any stretch before the first listed topic.
- These chapters never trigger a chapter trim. A feed can disable them (Feed Settings > Chapters > Chapters from show notes).

Chapters are served as a `podcast:chapters` JSON file and embedded in the MP3 as ID3 frames for players like Castro that read only embedded chapters. Re-running chapters from the episode page updates both. Timestamps in the episode description, such as "12:34 Topic" lines, are shifted by the same cuts in the served feed so they still point to the right moment. Clock times, such as "10:00 AM", are left unchanged. The Chapters Model in Settings selects the model; a small model, such as Haiku, works well.

Regenerate chapters runs on demand, outside the processing queue. Each attempt records its own result, usage, and episode log when log storage is enabled. It respects provider rate-limit holds and will not start while the episode is processing or regenerating chapters.

### Reprocessing Modes

An episode can be re-run without re-fetching it in four modes: Reprocess, Full Analysis, Recut Audio, and Re-detect Ads. See [Reprocessing](configuration.md#reprocessing) for what each does and which are bulk feed actions.

### Audio Analysis

Audio analysis runs automatically on every episode (lightweight, uses only ffmpeg):

- **Volume Analysis** - Detects loudness anomalies using EBU R128. Identifies sections mastered at levels different from the content baseline.
- **Transition Detection** - Finds abrupt frame-to-frame loudness jumps that indicate dynamically inserted ad (DAI) boundaries. Pairs up/down transitions into candidate ad regions.
- **Audio Enforcement** - After LLM detection, uncovered audio signals with ad language in the transcript are promoted to ads. DAI transitions with high confidence (>=0.8) or sponsor matches are also promoted. Existing ad boundaries are extended when signals partially overlap.
- **Audio Cue Templates** - When a feed has a learned cue template (a marked ding or stinger), an MFCC matcher finds that exact sound across the episode. It snaps a detected ad's edges to the nearest high-confidence cue, capped by the reviewer's max boundary shift. The cue never cuts on its own. See [Audio Cue Detection](audio-cues.md) for setup, cue types, and the opt-in cue-pair option.

### Nearby-Ad Merge

Within one ad break, spots are sometimes separated by brief transition music or silence. The nearby-ad merge pass collapses those gaps so the entire break is cut as a single span.

- The gap is measured by speech content in the transcript, not wall-clock time. Two ads merge when the speech between them falls below the **Ad break filler gap threshold** (Settings > Detection > Ad detection; default 12 seconds). Music, silence, and untranscribed regions count as nothing. Set it to 0 to disable.
- A 5-minute safety cap blocks a merge if the resulting span would exceed it, regardless of how little speech is in the gap.
- A merge is skipped if either ad or the merged span overlaps a user false-positive correction.
- Audio-cue evidence on the merged ads applies to the combined span.

### Boundary Sweeps After the Reviewer

The ad reviewer requires an LLM provider: System One and TypeSafe are not supported for it as of 2.103.1. Two additional passes can run on pass 1's ads after the reviewer step, both before the audio is cut. A reviewer "adjust" log line is therefore not always an ad's final boundary.

- **Terminal-start snap**: pulls a terminal cut's start to the nearest deep-silence splice point. It runs whenever there are cuts with splice evidence, whether or not the [ad reviewer](configuration.md#ad-reviewer) is enabled.
- **Tail completion**: pushes a cut's end forward when the transcript immediately after the reviewer-adjusted end still reads as ad content (a sponsor name, a URL, or a call-to-action). It counteracts the reviewer pulling an end back to or inside the detector's boundary and stranding a trailing CTA in the cut audio. It runs only when the reviewer is enabled; without one, the earlier boundary-extension pass does this work.

If you enable the reviewer, run it on a more capable model than detection; see [Ad Reviewer](configuration.md#ad-reviewer).

Both sweeps update the persisted marker and the active cut list together. An adjusted marker's `reviewer_original_start` / `reviewer_original_end` fields contain the pre-adjust detector bounds, and its live `start` / `end` reflect the last sweep to touch it. The `terminal_snap` and `tail_completed` flags note which ran.

### Segment Categories

**Opt-in, two ways:**

- Every category defaults to remove. A feed cuts every category until someone edits that feed's action map or the global default map to set one to keep, mark, or beep.
- Intro, outro, and recap are detected only when show-segments detection is enabled for a feed: a per-feed Inherit/On/Off choice that falls back to the global default on Inherit (the default). Sponsor, cross-promo, self-promo, and interaction are always detected. Setting intro to keep on a feed where show-segments detection resolves to off has no effect, since no intro marker is produced.

Every detected marker has a category: the type of content the span represents. The categories are Sponsor, Cross-promo, Self-promo, Interaction, Intro, Outro, and Recap; see [Configuration > Segment categories](configuration.md#segment-categories). Boundaries on music-heavy intro and outro segments are approximate, since the detector reads the transcript.

- Fingerprint and text-pattern detections inherit the matched pattern's stored category. Cross-fetch differential detections have none. Uncategorized detections default to sponsor.
- A pattern's category can be set when it is created (manual ad creation or import) and edited later in the pattern detail modal or via `PUT /api/v1/patterns/{id}`. This matters because a pattern categorized as keep-resolving (for example, cross-promo on a feed that keeps cross-promos) protects every span it matches.

Each category resolves to one of four actions: remove, beep, keep, or mark. Mark requires chapters to be enabled; see [Ad chapters](podcasting-2.0.md#ad-chapters). The actions, resolution order, and the **Segment actions** cards are in [Configuration > Segment categories](configuration.md#segment-categories). The episode page shows each marker's category as a chip. A short host ask flagged by the short ask setting retains its category and follows that category's action.

When LLM detections are trimmed against pattern-matched regions, only remove-resolving regions count as coverage, so a keep-resolving pattern match never shadows an overlapping remove detection.

A kept or marked marker is saved with `was_cut = false` and skips the parts of the pipeline that assume a cut:

- It bypasses validator hold rules and reviewer boundary checks.
- It is dropped from any pass-2 verification finding that overlaps it, rather than re-flagged as a miss.
- It is excluded from the "Detections Not Cut" count.
- It never creates corrections or cross-episode false-positive text, so it cannot poison pattern learning with a "not an ad" signal. It still feeds the pattern learner as a detection and applies its category to the learned pattern.

Kept markers also act as barriers to cuts around them:

- Edge refinement, the snap to 0:00, and boundary extensions do not grow a cut into a kept marker.
- The filler-gap, same-sponsor, and validator merges do not join two cuts across a kept marker.
- A heuristic pre- or post-roll, or a VAD head, tail, or signoff gap marker whose span overlaps a kept marker is not created. A VAD gap extension stops at a kept marker.

An ad between two kept segments therefore remains its own marker and is cut only if it qualifies on its own.

Changing an action map does not affect already-processed episodes. The **Re-render episodes with current segment actions** button (see [Configuration > Segment categories](configuration.md#segment-categories)) uses the single-episode recut path, which re-resolves actions.

### Cross-Fetch Differential

Dynamically inserted ads (DAI) are spliced into the audio by the publisher's ad server at download time, so two downloads of the same episode can contain different ads. MinusPod downloads the episode a second time with a different client signature and compares the copies. Audio that differs cannot be part of the show, so each differing region becomes an ad candidate without reading the transcript.

Every silence-delimited block in the run file is probed against the refetch and has its own measured correlation. A region becomes a candidate only when its correlation is at or below the **Correlation ceiling** setting (default 0.60). Qualifying blocks that touch merge into one candidate span. A candidate too stale to score cleanly (for example, after a different-length ad swap shifted the rest of the file) receives one retry with a widened search window.

A candidate cuts outright when it overlaps a marker another stage already found. Otherwise, it holds for review. The exception is a candidate shorter than the **Hold minimum length** setting (default 10 seconds, 0 disables the floor), which is dropped as likely re-roll noise. See [Configuration > Detection Tuning](configuration.md#detection-tuning) for both controls.

Corroboration by audio cues: On a feed with cue templates configured, a candidate cuts rather than holding in either of these cases. Its start or end falls within the normal cue-snap window of a template cue, or it is bracketed by a break-start/break-end cue pair. The refetch is scanned for the same template cues as the primary download. When the same cue appears in both, the offset between positions re-anchors the comparison timeline, absorbing fetch-to-fetch timing drift. **Cross-fetch differential detection is more accurate on feeds with cue templates configured**, since cues also help bound DAI slots. On any feed with heavy dynamic ad insertion, set up cues first (see [Audio Cue Detection](audio-cues.md)) before tuning the differential thresholds.

Corroboration by language: On a feed with a pinned transcription language, a stretch that came back empty or nearly empty is transcribed a second time with language detection enabled. When the recovered speech is in another language, runs for 5 seconds or more, and overlaps a candidate, the candidate cuts. Without a candidate, that speech remains in the audio. Parakeet reports no language, so this applies to the Whisper backends.

The global setting (Settings > Global defaults > Cross-fetch diff) has three positions:

- **Auto** (default): runs when MinusPod detects an ad platform or an audio URL on a known DAI prefix domain.
- **On**: always runs.
- **Off**: never runs.

New feeds and feeds set to Inherit use that choice; an explicit feed setting overrides it. The panel shows whether the stage currently runs on the feed. The trade-off is bandwidth: every new episode is downloaded twice, which also doubles the feed's download count in the publisher's stats.

Each detection found this way is tagged with the cross-fetch stage in the ad list. The episode header shows a "Cross-fetch: N inserted" badge when the comparison finds differing regions.

A category cannot distinguish a guest plugging their own show from a paid ad inserted for another podcast, since both are cross-promo. The differential can. A marker of any stage whose category resolves to Keep or Mark that overlaps a measured differential region (correlation at or below the ceiling) follows the feed's **Inserted ads** override. By default, that cuts it. The override can also beep it, mark it, keep it, or leave the category's action in place; see [Configuration > Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark).

Rejecting a differential detection as not an ad, held or not, still blocks that episode region from re-surfacing. It does not seed cross-episode false-positive text, because it was only a candidate and should not suppress matching on other episodes of the feed.

### Transcript Differential

When a feed's `podcast:transcript` tag points to a transcript created before the ads were spliced in, MinusPod diffs its own Whisper transcript against it. Any block of speech the publisher's copy omits is a candidate ad, with no audio refetch required.

- A gap releases its own hold when another stage's detection covers at least half of the gap.
- A detection that covers at least half of a gap's length is marked corroborated and gains confidence.
- A gap with no detection releases its hold for review, tagged "Upstream transcript omits this span". It never cuts by itself.

See [Upstream Transcript Differential](transcript-differential.md) for the mechanism, thresholds, and settings.

### Keep Content Only

Normal detection asks the model to find the ads. Keep content only flips the question: the model marks show content, and everything it does not mark is removed. This helps on feeds whose inserted ads never read like ads: cross-promos, host-read spots without sponsor language, or network filler that blends into the show.

Enable it per feed by setting **Processing mode** to Keep content only on the Feed page > Feed Settings. Cuts found this way receive a teal "Keep-content" badge in the episode ad list and are excluded from text-pattern learning.

Because the mode removes everything unmarked, a labeling mistake can cut real audio. Safety gates check each episode:

- The marked content must cover at least 55% of the runtime.
- No more than 45% may be removed in total.
- No single cut may exceed 25% of the episode or 7 minutes.

If any gate fails, or any transcript window comes back unlabeled, that episode silently falls back to normal ad removal. A feed in this mode can therefore still produce normally detected episodes.

The mode is experimental: spot-check the first few episodes after enabling it.

### Skip Ad Detection

Setting the per-feed **Processing mode** to Skip ad detection (Feed page > Feed Settings) keeps transcription, transcripts, and chapters. That mode skips every detection stage: first-pass detection, verification pass, audio-cue analysis, and the cross-fetch second download. No ads are detected or cut. The only cuts are the feed's own Chapter trim and description trim rules, so without them, the served audio matches the original. Chapters still make their own LLM call.

**Use publisher transcript and chapters** (Settings > Output > Transcripts and chapters, per-feed override in Feed Settings, off by default) changes where a Skip ad detection feed gets them. It applies only in this mode; every other mode ignores it.

- Transcript: if the episode's RSS item links a timed transcript (VTT, SRT, or JSON), MinusPod uses it rather than running Whisper. An untimed transcript, a failed fetch, or no transcript means Whisper runs as usual.
- The transcript must fit the audio. It is rejected when its last cue ends more than 5 s after the audio ends, or more than 10 s (the tail repair threshold) before the audio ends. Publishers often transcribe a master without the inserted ads, so a length mismatch sends the episode to Whisper.
- Publisher transcripts have no word timings. A transcript cue that overlaps a cut is omitted from the served VTT, so the VTT never shows text from removed audio.
- Chapters: embedded chapters come first, then the linked `podcast:chapters` JSON, even when the feed's chapter mode is Always generate. The chapter model runs only when the publisher provides fewer than two chapters. Chapter mode Off still means no chapters.
- Re-detect ads and automatic reruns reuse the stored publisher transcript when it came from the episode's current transcript URL and still fits the audio; otherwise it is fetched again. Reprocess always fetches it again. A Full Analysis reprocess that you start yourself transcribes the audio and does not use it. A feed switched back to another mode transcribes with Whisper again.
- When the publisher supplies both a usable transcript and enough chapters, the run loads no Whisper model and makes no chapter model call.
- The episode's run stats record what happened: `transcriptSource`, `upstreamTranscript` (`timed`, or the reason it was not used: `none`, `fetch_error`, `untimed`, `implausible`) and `chaptersSource` (`id3`, `upstream`, or `generated`).

Pass-through, on the same select, skips transcription and ad removal. It still serves through MinusPod, and audio may be transcoded for serving (see [Configuration > Pass-through mode](configuration.md#pass-through-mode)). The transcript and chapters the publisher links on the RSS item are imported as they are; without them, the episode has none.

### Detect Only

Setting the per-feed **Processing mode** to Detect only runs the standard detection pipeline but cuts nothing. It is for players that skip ads themselves.

- The served audio is the original. The served file is a copy of it, not a re-encode, and audio leveling does not run.
- The markers mean what they mean in standard mode: `adMarkers` lists what standard mode would cut, at original-audio timestamps, and corrections work the same way. `adsRemoved` counts those would-be cuts; `timeSaved` is 0 and `newDuration` equals `originalDuration`.
- The VTT transcript, the transcript text and the chapters are on the original timeline, the same one as the served audio and the markers.
- The verification pass does not run, since it re-scans and re-cuts the cut audio. Ads the first pass missed are not listed.
- A recut re-applies corrections and segment actions to the markers and serves the original again, with no ffmpeg pass. Recut episodes processed in another mode to switch them over, or back.
- Streaming JIT does not stream these feeds, since a stream is cut audio.

### Cue-Only Mode

Cue-only is experimental because it can cut audio that no language model has read. It cuts from cue pairs and previously learned ad patterns, with no LLM reading the transcript.

- Fingerprint, text-pattern, and cross-fetch differential detection still run and can cut on their own.
- The LLM detection pass, LLM boundary reviewer, verification pass, and LLM redetection are disabled.
- It requires at least one enabled ad-break-start and one enabled ad-break-end audio cue template on the feed.

See [Audio Cue Detection > Cue-only preset](audio-cues.md#cue-only-preset) for the template requirement, the per-feed safety policy, the bootstrap workflow, and the transcription toggle.

### Skipping the verification pass

The verification pass is a second detection sweep over the already-cut audio, so an episode that runs it pays for ad detection twice. The **Verification pass by default** setting (Settings > AI and transcription > Transcription) is Run verification or Skip verification. New feeds and feeds set to Inherit global use it; the **Verification** select under Feed settings > Advanced overrides it for one feed. Skipping leaves the first pass untouched and roughly halves the ad-detection LLM spend per episode. Chapters and the boundary reviewer make their own LLM calls either way, so total episode cost drops by less than half.

Skipping also changes two things:

- Ads the first pass missed remain in the audio, since nothing re-scans the output.
- A held differential detection that pass 2 would have corroborated and auto-approved waits in the review queue instead. A feed on this setting can therefore accumulate holds that pass 2 would have cleared.

Runs that skipped the pass are labeled "(no verification)" in the episode's run list. They record no verification result rather than a zero, which would read as a clean second scan.

The six processing modes (standard, detect only, keep content only, skip ad detection, pass-through, and cue-only) are selected from one **Processing mode** select; see [Episode Processing Workflows](workflows.md#processing-modes). When the REST API's underlying flags (`passthroughEnabled`, `skipAdDetection`, `detectionMode`) are set independently, they combine as follows. Pass-through beats skip ad detection, skip ad detection beats keep-content, and keep-content beats cue-only and detect only (a feed set to keep-content with skip on detects nothing). Cue-only and detect only are stored in `detectionMode` but can only be set with `processingMode`.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
