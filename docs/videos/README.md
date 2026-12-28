# Videos

[< Docs index](../README.md) | [Project README](../../README.md)

Short videos about MinusPod: a tour, the pipeline, and one per feature that
rewards a closer look. Each comes in a portrait cut for TikTok and other 9:16
feeds and a landscape cut for YouTube, a README, or a talk. Portrait is 1080x1920
and landscape is 1920x1080, both 30 fps H.264 without an audio track, so a caption
or music can be added in the posting app. The landscape cuts also play inline in the docs that cover each feature; see [Embedding in the docs](#embedding-in-the-docs).

| Video | Portrait | Landscape | Length | What it shows | Production |
|---|---|---|---|---|---|
| UI tour | [minuspod-demo.mp4](minuspod-demo.mp4) | [minuspod-demo-landscape.mp4](minuspod-demo-landscape.mp4) | 115 s | A tour of the web interface: the dashboard, the What's new dialog shown after an upgrade, the processing queue, detected ads, the waveform editor, review, patterns, search, stats, settings, and the 32 themes. The tour ends with the processing mode select on Add feed, then YouTube feeds: adding a show by name, SponsorBlock marks, the episode rating, and the YouTube settings. | Recorded from a running instance. |
| Getting started | [minuspod-getting-started.mp4](minuspod-getting-started.mp4) | [minuspod-getting-started-landscape.mp4](minuspod-getting-started-landscape.mp4) | 63 s | Adding a podcast on a phone and playing it without its ads, start to finish. In the installed app, you search for a podcast, add it, watch the episode move through the queue, and copy the feed URL. In a podcast app, you paste the URL, follow the show, download the episode, and play it. | Animated with placeholder data, source in [getting-started/](getting-started/). |
| How it works | [minuspod-how-it-works.mp4](minuspod-how-it-works.mp4) | [minuspod-how-it-works-landscape.mp4](minuspod-how-it-works-landscape.mp4) | 107 s | Follows one episode through all eleven pipeline stages, from download and transcription through ad detection, validation, and cutting to the published feed. The video ends with the learning loop and what happens when a stage fails. | Animated, source in [how-it-works/](how-it-works/). Follows [How It Works](../how-it-works.md) and [Episode Processing Workflows](../workflows.md). |
| First-time setup | [minuspod-setup.mp4](minuspod-setup.mp4) | [minuspod-setup-landscape.mp4](minuspod-setup-landscape.mp4) | 42 s | Walks a fresh install through first-run setup in the browser: choosing a password, confirming the feed address, saving the encryption key, and choosing how to use AdSieve. | Recorded on a disposable instance with an empty data folder, opened on localhost so no setup token is requested. |
| Review queue | [minuspod-review-queue.mp4](minuspod-review-queue.mp4) | [minuspod-review-queue-landscape.mp4](minuspod-review-queue-landscape.mp4) | 38 s | Takes a held detection from the queue to the waveform editor. The span is played and confirmed, the episode is recut, and the decision shows on the record. | Recorded. |
| Audio cues | [minuspod-audio-cues.mp4](minuspod-audio-cues.mp4) | [minuspod-audio-cues-landscape.mp4](minuspod-audio-cues-landscape.mp4) | 44 s | Finds a show's ad-break chime on one episode, then shows the cue templates and their health on the feed, the cross-episode scan, cuts that snapped to a cue, and the cue settings. | Recorded. |
| Processing modes | [minuspod-processing-modes.mp4](minuspod-processing-modes.mp4) | [minuspod-processing-modes-landscape.mp4](minuspod-processing-modes-landscape.mp4) | 73 s | Runs one episode under each of the five processing modes, then covers the segment categories and the remove, beep, keep, and mark actions. | Animated, source in [processing-modes/](processing-modes/). |
| Local feeds | [minuspod-local-feeds.mp4](minuspod-local-feeds.mp4) | [minuspod-local-feeds-landscape.mp4](minuspod-local-feeds-landscape.mp4) | 63 s | Creates a feed from your own files with cover art, uploads an episode, runs it through the pipeline, and finds it alongside your subscriptions. | Recorded. |
| Providers and cost | [minuspod-providers.mp4](minuspod-providers.mp4) | [minuspod-providers-landscape.mp4](minuspod-providers-landscape.mp4) | 48 s | Shows the two provider slots, a model selected for each stage, failover, and the spend ledger from provider down to a single episode. | Recorded. |
| Podcasting 2.0 | [minuspod-podcasting-2.mp4](minuspod-podcasting-2.mp4) | [minuspod-podcasting-2-landscape.mp4](minuspod-podcasting-2-landscape.mp4) | 37 s | Shows chapters and a transcript for the cut audio, the namespace tags in the served feed, and the chapter settings. | Recorded, plus one rendered feed excerpt. |
| Patterns | [minuspod-patterns.mp4](minuspod-patterns.mp4) | [minuspod-patterns-landscape.mp4](minuspod-patterns-landscape.mp4) | 57 s | Shows the list of learned patterns and the detail and edit forms of one pattern. A Pattern Cleanup run comes next, from Run now to approve and undo, then the cleanup ledger on a phone. | Recorded. |
| YouTube feeds | [minuspod-youtube.mp4](minuspod-youtube.mp4) | [minuspod-youtube-landscape.mp4](minuspod-youtube-landscape.mp4) | 71 s | Adds a YouTube show by searching for its name and previewing it, then opens the feed page and its YouTube panel. The rest covers SponsorBlock marks on an episode, rating, submitting reviewed segments, the status bar during a SponsorBlock outage, and the settings with a generated user ID. | Recorded. Rating, submit, and generate are answered by in-page mocks. |
| AdSieve | [minuspod-adsieve.mp4](minuspod-adsieve.mp4) | [minuspod-adsieve-landscape.mp4](minuspod-adsieve-landscape.mp4) | 62 s | Shows the AdSieve setting and its instance ID, then AdSieve patterns on the Patterns page with voting and Protect from sync. Next, it shares one of your own patterns, from the readiness check to the sent result, and it ends on the AdSieve statistics on a phone. | Recorded. Votes, Protect from sync, and the submit are answered by in-page mocks. The readiness check is the real read-only call. |

## Rebuilding the animated videos

Each animation is a single HTML canvas page, [how-it-works/index.html](how-it-works/index.html),
[processing-modes/index.html](processing-modes/index.html), or
[getting-started/index.html](getting-started/index.html), that holds its
constants and scenes. The drawing helpers, palette, caption layout, and the
frame driver that they share live in [lib/canvas.js](lib/canvas.js). Every frame is a
pure function of time, so [render.mjs](render.mjs) steps `window.render(t)` at
30 fps, screenshots each frame with Playwright, and ffmpeg encodes the sequence.
The logo comes from `frontend/public/logo-dark.svg`, and the colors mirror the
app's default Ayu dark theme tokens, so the video tracks the app's look.
The getting-started page also loads `frontend/public/icon-512.png` for the app
icon and the cover badge, and the podcast app it shows is invented.

```bash
cd docs/videos/how-it-works        # or docs/videos/processing-modes, docs/videos/getting-started
npm install                      # playwright, once
npx playwright install chromium  # once, if Chromium is not installed yet
npm run frames && npm run encode                      # portrait
npm run frames:landscape && npm run encode:landscape  # landscape
rm -rf frames
```

The scenes are drawn once, in portrait coordinates. The landscape layout keeps
the caption and the footer rail in a left column and scales the scene content
into the right side of the frame. `npm run preview -- --landscape` previews
that layout.

`npm run preview -- 2,25.5,49` writes single frames at those times to
`preview/` for checking a scene without a full render; with no times, it
writes the midpoint of every scene. Rendering requires network
access for the Roboto web font. `frames/` and `preview/` are gitignored.

Scenes, captions, and timings are the `add(...)` calls at the bottom of each
`index.html`: a duration, a headline, a subline, a draw function of local
time, and what to light up in the footer rail. The rail shows pipeline stages
in one video, the processing mode in another, and the journey's steps in the
third. The episode runtime and ad positions are constants at the top, and
every duration label is derived from them. A new
animation is a folder with an `index.html` that loads `../lib/canvas.js`,
defines its scenes, and ends with `finish(...)`, plus a copy of
`processing-modes/package.json` with its output names.

## Recording the screen-capture videos

The UI tour and the feature videos are screen recordings of a running
instance, driven by Playwright so every take is the same. The tooling lives in
[recordings/](recordings/):

| File | Role |
|---|---|
| `shoot.mjs` | Opens the instance in Chromium on a virtual X display and records one clip per beat with ffmpeg. |
| `helpers.mjs` | Scrolling, typing, section expanders, a wait for the waveform to draw, and the safeguards below. |
| `devices.json` | Pixel size, scale factor, and default X display of the phone, laptop, and desktop shapes. |
| `screenshot.mjs` | Headless screenshot of a page after some actions, for planning a beat before recording it. |
| `beats/<video>.mjs` | The beats of one video: a device, a URL, off-camera setup, and the on-camera actions. |
| `beats/<video>.json` | The cut: which clip, from when, for how long, with what caption, framed how. An optional `"crf"` (default 18) sets the H.264 quality, so a long landscape cut can fit under the upload cap; the UI tour uses 23. |
| `compose.py` | Frames each clip in a phone or laptop shape, adds the caption, and joins the beats with crossfades. |
| `targets.example.json` | The instance URL, the feeds and episodes each video uses, and the strings that must never appear. |
| `feedcard.mjs` | Renders a served RSS feed as a code card clip, for the Podcasting 2.0 video. |
| `ocrcheck.py` | OCR over a finished video for the same strings, the check that the DOM cannot do. |

Prerequisites: Node with Playwright and Chromium (`npm install` then
`npx playwright install chromium` in `recordings/`), `Xvfb`, `ffmpeg`, and
Python with Pillow, plus `rapidocr_onnxruntime` for the OCR check. Fonts come
from Liberation Sans.

1. Copy `targets.example.json` to `targets.json` and fill it in. It is
   gitignored. `leakPatterns` are regular expressions for your hostname, your
   feed host, and anything else that identifies the instance; `excludeShows`
   names podcasts that must remain out of frame.
2. Start one virtual display per device shape. The sizes are the pixel sizes
   that the recorder expects:

   ```bash
   Xvfb :97 -screen 0 1170x2532x24 -nolisten tcp &   # phone
   Xvfb :96 -screen 0 2000x1800x24 -nolisten tcp &   # laptop
   Xvfb :98 -screen 0 2880x1800x24 -nolisten tcp &   # desktop
   ```

3. Log in to the web UI and pass the session cookie, either as
   `MINUSPOD_SESSION=<value>` or as `MINUSPOD_COOKIES=/path/to/cookies.txt`.
4. Record the beats of a video, phone beats and laptop beats in separate runs:

   ```bash
   cd docs/videos/recordings
   node shoot.mjs beats/review.mjs phone queue
   node shoot.mjs beats/review.mjs laptop held modal confirm after
   ```

   Clips are written to `clips/<video>/<beat>.mp4`. Pull a frame with
   `ffmpeg -ss 3 -i clips/review/held.mp4 -frames:v 1 check.png` and look at it
   before moving on. A clip is cheap to redo.
5. Compose both cuts:

   ```bash
   python3 compose.py beats/review.json portrait
   python3 compose.py beats/review.json landscape
   ```

   The result is `out/<output>.mp4` and `out/<output>-landscape.mp4`, named by
   the `output` field of the beats file. Pass beat indexes after the mode to
   rebuild only those segments while tuning a crop or a caption.

A beat may export a `mock(page, T)` hook that registers `page.route` handlers before navigation. The YouTube beats use it to answer rating, submit, and generate in the page, so the instance is unchanged. The AdSieve beats do the same for votes, Protect from sync, and submit, let the read-only readiness check through with a placeholder Show ID, and add a catch-all that aborts any other write. Nothing is written to the instance or sent to AdSieve.

The UI tour beats live in `beats/demo.mjs` and are read-only: they navigate, scroll, and open dialogs, and never save, confirm, rate, submit, or generate anything.

Some beats change the instance: the review and patterns videos each confirm
a held marker and recut its episode, the patterns video sets one pattern's
category and starts a Pattern Cleanup run, the local feed video creates a
feed and uploads an episode, and processing an uploaded episode spends one
detection call. Take a
configuration export and a database backup first, and point `targets.json` at
an episode that you are happy to see change.

The setup video requires a fresh data folder, so it runs against a disposable instance with `MINUSPOD_REQUIRE_AUTH=true` and no `BASE_URL`, setup token, or passphrase, opened directly on localhost. Its beats file sets `SETTINGS` for no session cookie, a drawn pointer, and visible password inputs. Point `TARGETS` at a targets file for that instance and reset the data folder before every take.

Five safeguards keep instance details out of the video. Before a take, and
every 400 ms while it runs, `hideSensitive` walks the rendered text, image alt
text, and input values, including a dropdown's selected value. It blanks the row or field
around anything that matches a pattern from `targets.json`, and around any URL
in an input, except the default AdSieve server URL. Empty inputs are never hits. `leakCheck` runs the same walk and rejects the take if a match is
still visible, so a dialog or toast opened mid-beat is covered as well. After
composing, `ocrcheck.py out/*.mp4` reads every second of the finished video,
because the frontend can draw text that the DOM check does not see, such as chart
labels on a canvas.

Two more work on what the page receives. When `targets.json` has `excludeShows`,
`dropExcludedShows` filters the app's own `GET /api/v1/` JSON responses in the
browser and removes any list item that mentions an excluded show, so no card,
chart bar, search row, or dropdown entry is drawn for it. Nothing is sent to or
changed on the instance. Episode IDs shown as text, "episode" followed by 8 hex
characters, are rewritten on the page to the placeholder `a1b2c3d4` rather than
being blanked. A pattern dialog's "Origin episode" and "Podcast" values become
`a1b2c3d4e5f6` and `example-podcast` the same way, as soon as the dialog opens,
and `leakCheck` rejects a take if "Origin episode" shows anything else.

To add a video, write `beats/<name>.mjs` with a `BEATS` object (`dev`, `url`
or a function of the targets, optional `prep`, `run`), a matching
`beats/<name>.json` with the `output` name and the beat list, and record. A
laptop crop is given in source pixels (`[x, y, w, h]` on the 2000x1800
capture); the landscape cut reshapes it around the same center.

The feed excerpt in the Podcasting 2.0 video is not a recording. Fetch the
served RSS of the demo feed and run `node feedcard.mjs feed.xml`: every URL
loses its query string, every host except the namespace hosts becomes
`example.com`, and the result is an 8 s laptop-sized clip at
`clips/p20/feedxml.mp4` that the composer frames like any other clip.

## Embedding in the docs

GitHub shows a video player only for files uploaded via its own editor, as
`github.com/user-attachments/assets/...` URLs. A video committed in the repo,
linked or wrapped in a `<video>` tag, renders as a plain link. Each
landscape cut was therefore dropped into a comment on the pull request that added it,
and the doc that covers the feature includes that URL on a line of its own:

| Video | Embedded in |
|---|---|
| UI tour | [Project README](../../README.md), [Web Interface](../web-interface.md) |
| Getting started | [Project README, Quick start](../../README.md#quick-start), [Finding Feeds & Usage](../feeds-and-usage.md) |
| How it works | [How It Works](../how-it-works.md) |
| First-time setup | [Installation, Quick Start](../installation.md#quick-start), [Docker Desktop](../docker-desktop.md#open-minuspod-and-add-a-feed) |
| Review queue | [Web Interface, Held for Review](../web-interface.md#held-for-review) |
| Audio cues | [Audio Cue Detection](../audio-cues.md) |
| Processing modes | [Episode Processing Workflows, Processing modes](../workflows.md#processing-modes) |
| Local feeds | [Local Feeds](../local-feeds.md) |
| Providers and cost | [LLM Providers](../llm-providers.md) |
| Podcasting 2.0 | [Podcasting 2.0](../podcasting-2.0.md) |
| Patterns | [Pattern Cleanup](../pattern-cleanup.md) |
| YouTube feeds | [YouTube Feeds](../youtube-feeds.md) |
| AdSieve | [AdSieve](../adsieve.md) |

To replace a video, re-record or re-render it and commit the new files here.
Then drag the new landscape file into a comment on a pull request or issue in
this repository, copy the asset URL that GitHub puts in the comment, and swap it in
on the doc above. The upload cap is 10 MB per file on a free plan; every
landscape cut here is below it. Keep the comment, so there is a record of where
the asset came from.

[< Docs index](../README.md) | [Project README](../../README.md)
