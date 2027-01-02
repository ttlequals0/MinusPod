# Episode Processing Workflows

[< Docs index](README.md) | [Project README](../README.md)

This page shows every way MinusPod can process an episode, in pictures. For the behavior
behind each stage, see [How It Works](how-it-works.md).

---

## Contents

| Section | What it shows |
|---|---|
| [The job](#the-job) | How an episode shrinks from published audio to served audio |
| [How work arrives](#how-work-arrives) | Polling, announcements, and on-demand play entering one queue |
| [The Whisper pool](#the-whisper-pool) | Concurrent remote Whisper transcription before the pipeline |
| [Streaming JIT](#streaming-jit) | On-demand chunked streaming on the stream lane, followed by a full run |
| [The standard pipeline](#the-standard-pipeline) | All 11 stages from download through published RSS feed |
| [Running without an LLM](#running-without-an-llm) | What still runs when the LLM provider is set to None |
| [The YouTube pipeline](#the-youtube-pipeline) | Discovery, the SponsorBlock gate, early pattern pass, fallback, watch window, and recuts |
| [Five kinds of evidence, five outcomes](#five-kinds-of-evidence-five-outcomes) | Free hints, paid model calls, System One batching, and gate outcomes |
| [Processing modes](#processing-modes) | The per-feed presets, stage matrix, Direct mode, and pass-through streaming |
| [Re-running an episode](#re-running-an-episode) | Which stages each re-run action runs, reuses, or skips |
| [Learning loop](#learning-loop) | How detections become free patterns across show, network, and global scope |
| [When something breaks](#when-something-breaks) | Partial cuts, offline queuing, held markers, and hard failures |

## The job

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-overview-dark.svg">
  <img alt="A published episode with pre-roll, mid-roll, and post-roll ads, and the shorter file MinusPod serves in its place" src="images/wf-overview-light.svg">
</picture>

The listener subscribes to a MinusPod address once. Everything below happens
behind that address.

---

## How work arrives

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-arrival-dark.svg">
  <img alt="Scheduled poll, publisher announcement, and listener playback all feed one queue that processes a single episode at a time" src="images/wf-arrival-light.svg">
</picture>

---

## The Whisper pool

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-pool-dark.svg">
  <img alt="A waiting queue of episodes feeding a Whisper pool that transcribes four at once, which then hand off to the pipeline" src="images/wf-pool-light.svg">
</picture>

The diagram shows four concurrent episodes as an example.

- `WHISPER_POOL_MAX_EPISODES` accepts 1 to 16 (Default: 1). Out-of-range values are clamped.
- `WHISPER_POOL_MAX_REQUESTS` (1 to 64, Default: 4) limits how many transcription requests are in flight at once.

With the pool disabled (Default: off), one episode runs at a time. Enable it and increase
its per-episode limit to transcribe several at once; the rest wait in the queue
and start as slots free. Each running episode flows through the same pipeline
once its transcript is ready.

The pool activates only on the remote Whisper API backend. With local
transcription, it remains inactive and reports a per-episode limit of 1 whatever
the setting indicates because the local model runs in a single helper process.

Whatever the backend, only the background leader worker runs episodes. A
reprocess or play request that reaches another gunicorn worker is queued, and
the leader's dispatcher picks it up on its next pass, within 30 seconds.

---

## Streaming JIT

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-streaming-dark.svg">
  <img alt="A play request for an unprocessed episode claims an open stream slot, transcribes and detects ads in chunks with lookahead, streams cut audio over the held HTTP connection, and queues a follow-up full run unless disabled" src="images/wf-streaming-light.svg">
</picture>

With **Stream unprocessed episodes** enabled (`STREAM_JIT_ENABLED=true`, Default: off), a podcast app that plays an unprocessed episode receives cut audio as chunks complete rather than HTTP 503. See [How It Works > Streaming JIT](how-it-works.md#streaming-jit) and [Configuration > Streaming JIT](configuration.md#streaming-jit).

- **Admission.** Streams run in their own lane and ignore the processing schedule, but pausing processing blocks new streams. If no slot is free (`STREAM_SLOTS`, 0 to 8, Default: 1), the normal HTTP 503 and queue apply. The same applies if a worker hits its listener cap (`STREAM_HOLDS_PER_WORKER`, 1 to 64, Default: 4). Culvert relay requests, YouTube feeds, pass-through episodes, cue-only, skip-detection, and LLM-disabled feeds are not streamed.
- **Chunked preview.** MinusPod downloads the original and processes it in chunks through transcription, LLM detection, and encoding. By default, the first chunk is 30 seconds and later chunks are 60 seconds, with up to 60 seconds of lookahead. The held HTTP response tails the preview file and remains at most 600 seconds ahead of the furthest listener. It settles after 120 seconds with no listener.
- **Follow-up run.** Once the stream completes or settles, the episode status becomes **Streamed** with provisional detections, and corrections remain locked until the normal run completes. With **Full process after a stream** enabled (`STREAM_FOLLOWUP_ENABLED`, Default: on, overridable per feed), MinusPod queues a normal pipeline run whose audio replaces the preview. With follow-up disabled, the preview remains the episode unless the stream failed.
- **Trade-offs.** The preview omits audio fingerprints, text patterns, the validator, the reviewer, loudness leveling, the verification pass, chapters, and Podcasting 2.0 assets. Both the preview and the follow-up run transcribe and call the LLM. Reverse proxies must disable response buffering on audio routes.

---

## The standard pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-pipeline-dark.svg">
  <img alt="Eleven pipeline stages from download through publish, with the second download and audio analysis running in parallel" src="images/wf-pipeline-light.svg">
</picture>

Long episodes transcribe in chunks sized to fit GPU memory. Chunk preparation
(an ffmpeg cut and normalize pass) runs ahead of the GPU, so the next chunks are
ready while one transcribes. The verify pass re-transcribes the cut file the
same way. On a hosted Whisper API, transcription is billed alongside the amber
LLM stages; on a local GPU, transcription costs only time.

---

## Running without an LLM

With the LLM provider set to None, the standard pipeline skips every stage that calls a model and runs the rest. Publisher and ad chapters are kept. Text and audio matching require saved patterns, which you add by marking ads. The detectors, what is disabled, and where patterns and fingerprints come from are covered in [Running without an LLM](llm-providers.md#running-without-an-llm).

The run completes as a normal run: not degraded, and not counted toward the retry limit. An episode without detections publishes uncut, or waits for review when manual approval is enabled. Retry ad detection and Reprocess apply any pattern added since.

---

## The YouTube pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-youtube-dark.svg">
  <img alt="Six stages across three bands: discovery, serving, and background metadata backfill; the SponsorBlock gate with probes, an early pattern pass on the first miss, LLM fallback, and watch window; and cutting, transcript, and served cut" src="images/wf-youtube-light.svg">
</picture>

A YouTube feed has no upstream RSS, so MinusPod builds the episode list and waits for community SponsorBlock marks before cutting. Each step is detailed in [YouTube Feeds](youtube-feeds.md).

- **Discovery.** On the normal feed refresh schedule, MinusPod lists the playlist, channel, or single video. It uses the YouTube Data API when a key is set and yt-dlp otherwise. Private and deleted entries are hidden.
- **Serving.** The served feed lists every discovered episode with its upload date. Nothing is processed at discovery: the first play of an unprocessed episode starts processing, and the podcast app is told to retry until the cut is ready.
- **SponsorBlock gate.** An episode waits the processing delay, then MinusPod probes SponsorBlock a set number of times at a fixed interval.
  - The first probe that finds marks queues the episode.
  - **Cut known ads while waiting for SponsorBlock** (Default: on, global only, standard-mode feeds only) adds an early pattern pass. The first check after the delay that finds no marks runs it immediately. It uses saved audio fingerprints and text patterns without calling the LLM, publishing the episode as "Known ads only" while probes continue. Later marks or an LLM fallback run replace the early version, though podcast apps that auto-download immediately may retain the early version until they re-fetch.
  - If no marks appear after the last probe, the LLM pipeline runs as a fallback.
  - With the fallback disabled, the episode enters a watch window and is checked at the watch interval until the watch ceiling. It then runs the LLM pipeline or, with the ceiling setting disabled, retains the early version or is served as published.
- **Cutting.** Marks are cut as given, without an LLM call. Learned patterns (audio fingerprints and text patterns) always run, and MinusPod learns new patterns from the marks it cuts. Pass 1 detection, a per-feed switch (Default: off), adds the LLM on top and cuts both sets of segments. If the marks change during the watch window, the episode is recut from the retained original.
- **Transcript.** When captions exist and the captions setting is enabled, they become the transcript, and Whisper is skipped. Creator chapters are reused, so the chapter generation call is skipped as well.
- **Metadata backfill.** A background pass fills missing descriptions and exact publish times from each video's metadata, for up to 10 episodes per refresh pass, without downloading.

Global settings are under Settings > General > YouTube. The delay, probe, fallback, ceiling, captions, private-video hiding, transcription fallback, and Shorts settings can be overridden per feed. The watch interval and ceiling are global only. See [Configuration](configuration.md#youtube) for the full table.

---

## Five kinds of evidence, five outcomes

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-detection-dark.svg">
  <img alt="Acoustic match, known script, copy comparison, and audio signals are free; the model call is paid. All five feed one decision gate that cuts, beeps, keeps, holds, or rejects" src="images/wf-detection-light.svg">
</picture>

Four of the five cost nothing. Fingerprints, learned scripts, and the two-copy
comparison are gathered before the model reads the transcript and go into its
prompt as hints. Audio signals are measured then too, but promote or extend
a cut only after detection runs. Every proposal still has to clear the gate.

System One scores a window as one request with one question per line; see the diagram below and [System One](system-one.md#how-detection-is-scored).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-systemone-dark.svg">
  <img alt="A transcript split into overlapping windows, where the overlap is scored twice. One window becomes one request: a shared state, one question per line split into batches that include the same state, and a prefill per batch. A prompt token budget splits oversized windows. Yes or no answers feed the decision gate, which cuts, holds, or keeps" src="images/wf-systemone-light.svg">
</picture>

---

## Processing modes

Each feed has one mode. Changing it does not change the published address.

Direct mode lists a feed's episodes and processes nothing. The served feed differs from the feed of a processed show only in its enclosures. Each enclosure names the publisher's own audio address, type, and length, so a podcast app downloads the audio from the publisher and no ad is cut. The mode is for subscribed feeds with an upstream RSS address.

- A request to the episode's MinusPod audio address, for example from an older link, receives a 302 redirect to the publisher's audio. The server first checks that address under the feed's fetch rules, and a rejected address returns 404. Nothing is downloaded or queued.
- A refresh lists new episodes and never queues them, and auto-process does not apply. Transcribing, detecting, cutting, and Streaming JIT are unavailable. Each processing action returns 409 and starts nothing.
- Processed audio that remains on disk from an earlier mode is not served and is not listed. Retention removes it later. Switching the mode back to Standard or another mode resumes processing for new episodes, and the history of the feed is retained.
- A paired app reports the `direct` playback state for every episode of the feed and plays `publisherAudioUrl`. A feed that a paired device adds is a direct feed until a device asks for MinusPod processing. See [API and webhooks > The library](api-and-webhooks.md#the-library).
- Subscribers of the MinusPod feed address receive the direct enclosures, so an app that plays them never contacts the server for audio. The server records no download for them.

A single episode can also be set to pass-through, which overrides the feed mode
for that episode only and skips transcription, detection, and editing. The audio
may still be transcoded for serving, so pass-through means no ad removal, not
byte-identical audio. Set it from the episode page's Reprocess menu, or select
episodes on the feed page and use the bulk pass-through action.

On a pass-through feed, Reprocess, Full
reprocess, or Re-detect ads on an episode (or a multi-select, or Reprocess all)
runs the normal pipeline for those episodes and keeps them processed until you set them to pass-through again.
New episodes and automatic reruns remain pass-through.

When a podcast app plays a pass-through episode that is not yet downloaded, MinusPod streams the publisher's MP3 to that first request while it downloads and saves the file, so playback starts without a wait.
A request for a byte range, a second listener during the download, audio that is not MP3, and feeds that require approval still receive HTTP 503 with `Retry-After: 30`, then the saved file on a subsequent request.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-modes-dark.svg">
  <img alt="Standard, keep content only, cue-only, skip ad detection, and pass-through, each with the shape of audio it produces" src="images/wf-modes-light.svg">
</picture>

| Stage | Standard | Keep content | Cue-only | Skip detection | Pass-through |
|---|:-:|:-:|:-:|:-:|:-:|
| Transcribe | Yes | Yes | Optional | Yes | No |
| Second download | Per feed | Per feed | Per feed | No | No |
| Audio analysis | Yes | Yes | Yes | No | No |
| Model reads transcript | Yes | Inverted | No | No | No |
| Learned patterns | Match, learn | Match only | Match, learn | No | No |
| Verify pass | Per feed | Per feed | No | No | No |
| Audio edited | Yes | Yes | Yes | Trim rules only | No |
| Transcript, chapters | Yes | Yes | Optional | Yes, or publisher's | Publisher's, if linked |

**Keep content safety net.** The episode automatically falls back to standard detection
unless all of the following conditions hold:

- Marked content covers at least 55% of the runtime.
- No single cut exceeds 7 minutes or a quarter of the episode.
- Every transcript window returns labeled.

This video shows one episode under each of the five modes, then segment categories and the remove, beep, keep, and mark actions. The portrait cut and the file are listed in [Videos](videos/README.md).

https://github.com/user-attachments/assets/42556bb7-408a-451a-acb4-315847dab8e7

---

## Re-running an episode

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-rerun-dark.svg">
  <img alt="Reprocess, Full reprocess, Re-detect ads, and Recut audio, showing which pipeline stages each mode runs, reuses, or skips" src="images/wf-rerun-light.svg">
</picture>

Reprocess and Full reprocess transcribe the audio again and replace the saved
transcript once the new one exists. Re-detect ads reuses the saved transcript,
so it skips episodes that have none.

**Episode corrections on reprocess** in Settings > General > Global defaults
determines whether those three modes discard the episode's saved corrections
(confirmations, trims, rejections, and manual ads). Only a rerun that you start
discards them; automatic reruns and Recut audio always keep them. See
[Episode corrections on reprocess](web-interface.md#reprocess-corrections-policy).

---

## Learning loop

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-learning-dark.svg">
  <img alt="Detected ads become stored patterns that match for free on later episodes, widening from one show to a network to global scope" src="images/wf-learning-light.svg">
</picture>

Every pattern has its own confirmation and false-positive counts. A pattern that you
created or confirmed cuts what it matches even in a category set to Keep or
Mark, unless you change the Known ad patterns override; a pattern that the system learned
automatically follows the category actions set for the feed.

Sharing is opt-in: nothing local is published unless you submit it.

### Working with a pattern's audio

Open a pattern on the Patterns page and select its Audio tab. What each control does is covered in [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints). Use the Audio tab for the following tasks:

- **Stop a pattern matching by sound.** Turn the Audio switch off. The pattern continues to match by text. To stop both, disable the entire pattern.
- **A match cuts the wrong span.** Under Recent matches, press Play to hear it, then Not this ad. The match stops counting, and the existing reject correction is saved for that episode. If the stored ad itself is wrong, use Edit edges instead.
- **Fix the stored ad's edges.** Press Edit edges, move the start or end on the source episode, listen, and save. The fingerprint is rebuilt from the new span; the episode's markers and cuts are not changed. The editor uses the latest retained, non-rejected match in scope, falling back to the recorded origin. If neither has source audio, Edit edges remains disabled with a reason.
- **Remove the audio and keep the text.** Press Delete audio. The fingerprint and its history are removed, and automatic detection does not create a new one. Adjusting the ad or pressing Add audio to pattern later does.
- **Give a text-only pattern audio.** On a text-pattern detection in Detected Ads or on an episode page, press Add audio to pattern. It fingerprints the detection's span as shown. To use other edges, adjust the ad first. From the pattern dialog, the same action builds audio from the pattern's own marker when its episode still has an original.

---

## When something breaks

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-failure-dark.svg">
  <img alt="A failed model call publishes partial cuts, an offline endpoint parks the episode, and an uncertain cut is held rather than applied" src="images/wf-failure-light.svg">
</picture>

A run with no free evidence to fall back on, or one that died on a bad API key,
fails outright and waits for you on the episode page. The offline queue (Default: off)
remains disabled until you enable it; without it, an unreachable endpoint retries and then gives up.

---

<sub>The diagrams are generated. Edit
[`scripts/generate_workflow_diagrams.py`](../scripts/generate_workflow_diagrams.py)
and re-run it to rebuild the diagrams in `docs/images/` (`wf-*`, `adsieve-*`, and `culvert-*`). Colors come from the
`index.css` tokens, so they track the app's theme.</sub>

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
