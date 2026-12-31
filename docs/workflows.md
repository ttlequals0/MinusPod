# Episode Processing Workflows

[< Docs index](README.md) | [Project README](../README.md)

This page shows every way MinusPod can process an episode, in pictures. For the behavior
behind each stage, see [How It Works](how-it-works.md).

---

## Contents

- [The job](#the-job)
- [How work arrives](#how-work-arrives)
- [The Whisper pool](#the-whisper-pool)
- [The standard pipeline](#the-standard-pipeline)
- [Running without an LLM](#running-without-an-llm)
- [The YouTube pipeline](#the-youtube-pipeline)
- [Five kinds of evidence, five outcomes](#five-kinds-of-evidence-five-outcomes)
- [Processing modes](#processing-modes)
- [Re-running an episode](#re-running-an-episode)
- [Learning loop](#learning-loop)
- [When something breaks](#when-something-breaks)

## The job

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-overview-dark.svg">
  <img alt="A published episode with pre-roll, mid-roll and post-roll ads, and the shorter file MinusPod serves in its place" src="images/wf-overview-light.svg">
</picture>

The listener subscribes to a MinusPod address once. Everything below happens
behind that address.

---

## How work arrives

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-arrival-dark.svg">
  <img alt="Scheduled poll, publisher announcement and listener playback all feed one queue that processes a single episode at a time" src="images/wf-arrival-light.svg">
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
the leader's dispatcher picks it up on its next pass, within 30 s.

---

## The standard pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-pipeline-dark.svg">
  <img alt="Eleven pipeline stages from download through publish, with the second download and audio analysis running in parallel" src="images/wf-pipeline-light.svg">
</picture>

Amber badges mark the stages that make an LLM call. Transcription is billed as well
if you point it to a hosted Whisper API; on a local GPU, it costs only time.

Long episodes transcribe in chunks sized to fit GPU memory. Chunk preparation
(an ffmpeg cut and normalize pass) runs ahead of the GPU, so the next chunks are
ready while one transcribes. The verify pass re-transcribes the cut file the
same way.

---

## Running without an LLM

With the LLM provider set to None, the standard pipeline skips every stage that calls a model and runs the rest. Publisher and ad chapters are kept. Text and audio matching require saved patterns, which you add by marking ads. The detectors, what is disabled, and where patterns and fingerprints come from are covered in [Running without an LLM](llm-providers.md#running-without-an-llm).

The run completes as a normal run: not degraded, and not counted toward the retry limit. An episode without detections publishes uncut, or waits for review when manual approval is enabled. Retry ad detection and Reprocess apply any pattern added since.

---

## The YouTube pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-youtube-dark.svg">
  <img alt="Six stages from top to bottom: discover, serve, wait, cut, transcript and serve the cut. Beside the wait stage, marks found are queued and no marks leads to an LLM fallback or watch window. A background backfill fills descriptions and times" src="images/wf-youtube-light.svg">
</picture>

A YouTube feed has no upstream RSS, so MinusPod builds the episode list and waits for community SponsorBlock marks before cutting. Each step is detailed in [YouTube Feeds](youtube-feeds.md).

- **Discovery.** On the normal feed refresh schedule, MinusPod lists the playlist, channel, or single video. It uses the YouTube Data API when a key is set and yt-dlp otherwise. Private and deleted entries are hidden.
- **Serving.** The served feed lists every discovered episode with its upload date. Nothing is processed at discovery: the first play of an unprocessed episode starts processing, and the podcast app is told to retry until the cut is ready.
- **SponsorBlock gate.** An episode waits the processing delay, then MinusPod probes SponsorBlock a set number of times at a fixed interval.
  - The first probe that finds marks queues the episode.
  - If none appear after the last probe, the LLM pipeline runs as a fallback.
  - With the fallback disabled, the episode enters a watch window and is checked at the watch interval until the watch ceiling. It then runs the LLM pipeline or, with the ceiling setting disabled, is served as published.
- **Cutting.** Marks are cut as given, without an LLM call. Learned patterns (audio fingerprints and text patterns) always run, and MinusPod learns new patterns from the marks it cuts. Pass 1 detection, a per-feed switch (Default: off), adds the LLM on top and cuts both sets of segments. If the marks change during the watch window, the episode is recut from the retained original.
- **Transcript.** When captions exist and the captions setting is enabled, they become the transcript, and Whisper is skipped. Creator chapters are reused, so the chapter generation call is skipped as well.
- **Metadata backfill.** A background pass fills missing descriptions and exact publish times from each video's metadata, for up to 10 episodes per refresh pass, without downloading.

Global settings live in Settings > General > YouTube. The delay, probe, fallback, ceiling, captions, private-video hiding, transcription fallback, and Shorts settings can be overridden per feed. The watch interval and ceiling are global only. See [Configuration](configuration.md#youtube) for the full table.

---

## Five kinds of evidence, five outcomes

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-detection-dark.svg">
  <img alt="Acoustic match, known script, copy comparison and audio signals are free; the model call is paid. All five feed one decision gate that cuts, beeps, keeps, holds or rejects" src="images/wf-detection-light.svg">
</picture>

Four of the five cost nothing. Fingerprints, learned scripts, and the two-copy
comparison are gathered before the model reads the transcript and go into its
prompt as hints. Audio signals are measured then too, but promote or extend
a cut only after detection runs. Every proposal still has to clear the gate.

System One scores a window as one request with one question per line; see the diagram below and [System One](system-one.md#how-detection-is-scored).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-systemone-dark.svg">
  <img alt="A transcript split into overlapping windows, where the overlap is scored twice. One window becomes one request: a shared state, one question per line split into batches that include the same state, and a prefill per batch. A max prompt tokens budget splits oversized windows. Yes or no answers feed the decision gate, which cuts, holds or keeps" src="images/wf-systemone-light.svg">
</picture>

---

## Processing modes

Each feed has one mode. Changing it does not change the published address.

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
  <img alt="Standard, keep content only, cue-only, skip ad detection and pass-through, each with the shape of audio it produces" src="images/wf-modes-light.svg">
</picture>

| Stage | Standard | Keep content | Cue-only | Skip detection | Pass-through |
|---|:-:|:-:|:-:|:-:|:-:|
| Transcribe | yes | yes | optional | yes | no |
| Second download | per feed | per feed | per feed | no | no |
| Audio analysis | yes | yes | yes | no | no |
| Model reads transcript | yes | inverted | no | no | no |
| Learned patterns | match, learn | match only | match, learn | no | no |
| Verify pass | per feed | per feed | no | no | no |
| Audio edited | yes | yes | yes | trim rules only | no |
| Transcript, chapters | yes | yes | optional | yes, or the publisher's | publisher's, if linked |

**Keep content safety net.** The episode automatically falls back to standard detection
unless all of the following conditions hold:

- Marked content covers at least 55% of the runtime.
- No single cut exceeds 7 minutes or a quarter of the episode.
- Every transcript window comes back labeled.

This video shows one episode under each of the five modes, then segment categories and the remove, beep, keep, and mark actions. The portrait cut and the file are listed in [Videos](videos/README.md).

https://github.com/user-attachments/assets/63d7ee89-9393-4c74-a00f-131c42cc570d

---

## Re-running an episode

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-rerun-dark.svg">
  <img alt="Reprocess, full analysis, re-detect ads and recut audio, showing which pipeline stages each one runs, reuses or skips" src="images/wf-rerun-light.svg">
</picture>

Reprocess and full analysis transcribe the audio again and replace the saved
transcript once the new one exists. Re-detect ads reuses the saved transcript,
so it skips episodes that have none.

Whether those three modes clear prior per-episode corrections (confirmations,
trims, rejections, and manual ads) is controlled by **Episode corrections on
reprocess** in Settings > General > Global defaults (**Keep prior confirmations
and rejections** (default), **Discard prior confirmations and rejections**, or
**Discard if original audio exists, else keep**). Recut always keeps episode
corrections, and learned patterns are never deleted.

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

Open a pattern on the Patterns page and select its Audio tab. What each control does is covered in [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints). The common jobs:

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
