# Audio Cue Detection

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [How it finds the cue](#how-it-finds-the-cue)
- [Cue types](#cue-types)
- [Marking a cue](#marking-a-cue)
- [Finding cues automatically](#finding-cues-automatically)
- [Finding cues across episodes](#finding-cues-across-episodes)
- [Managing cues](#managing-cues)
- [Cue matches on an episode](#cue-matches-on-an-episode)
- [Settings](#settings)
- [Cue-only preset](#cue-only-preset)
- [Per-feed overrides](#per-feed-overrides)
- [Requirements and notes](#requirements-and-notes)
- [Screenshots](#screenshots)

Some shows play a short non-spoken cue, such as a chime or stinger, right before or after
an ad break. The transcript cannot capture it, so detection is a beat late.
A cue never marks an ad on its own: the model must still find ad content in the
transcript, and the cue only sharpens an ad's boundaries. The one exception is
the opt-in cue-pair setting below, which can propose a missed break for the
reviewer to evaluate.

Audio cue detection (Default: off) is enabled under Settings > Experiments >
Audio Cue Detection. It applies only to episodes processed after you enable it.

**Cross-fetch differential detection is significantly more accurate on feeds
with cue templates configured.** See
[Cross-Fetch Differential](how-it-works.md#cross-fetch-differential).

Finding a cue on one episode, templates and their health on the feed, the cross-episode scan, cuts that snapped to a cue, and the settings. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/00dca57c-4d5b-40a1-b09f-94e8fc1a46aa

## How it finds the cue

There are two ways to find a cue, both gated by the master toggle:

- **Per-feed templates (recommended).** You mark the exact sound once on a recent
  episode, and the server finds that same sound on every other episode of the
  feed. A template can move an ad's edges. When a feed has at least one enabled
  template, it is used rather than the spectral fallback.
- **Spectral fallback.** When a feed has no templates and the experiment is enabled,
  an extra ffmpeg pass band-passes the audio to the cue's frequency band and
  flags brief loudness bursts that stand out from the in-band speech baseline.
  Each burst is handed to the detector as an `audio_cue` signal. The spectral
  path is evidence only; it never moves an edge.

After detection, a boundary-snap pass moves the start and end of a detected ad to
the nearest high-confidence cue, capped by the reviewer's Max boundary shift, so
the cut falls on the chime. A text-pattern ad whose outro phrase pulled the end
inside the matched read may also snap to an end cue anywhere between that end and
the match boundary, past the shift cap. An ad whose edge was moved this way shows
a "Cue snapped" badge in the detected-ads list on the episode page.

### Remove cue with ad

Ad-break templates include **Remove cue with ad** (Default: on). Disable it in the capture dialog or template list to keep that cue with the program.

When enabled:

- An ad starts 0.05 seconds before its opening cue and ends 0.05 seconds after its closing cue.
- The reviewer's maximum boundary shift applies to the edge actually used, including the cue's full length. A cue beyond that cap leaves the edge unchanged.
- Cue-pair cuts include each cue whose removal option is enabled, and their maximum duration and episode-fraction guards count those cue spans. The minimum break still measures the gap between cues.

Show intro, show outro, and content-transition cues remain program audio. A transition cue enabled for snapping keeps its cue span outside the cut. Saved manual trims and protected content still take precedence.

API metadata, creation, and updates use `removeWithAd` (boolean). Cue-template export and import preserve it; an older imported template without the field is treated as true.

### Block reach

Some breaks open with a bumper cue, then run several reads with host lead-ins and promos between them. The detector may find only the reads, so the cut starts late and leaves the gaps. **Block reach** (`audioCueBlockReachSeconds`, per feed `cueBlockReachOverride`, 0 to 600 seconds, Default: 0, off) fixes that after review has finished.

- **Anchor.** An ad-break cue (role `boundary` or `start`) at or above the snap confidence floor anchors the first cut that begins within the reach of the cue's end. That cut's start moves back to the cue. The start falls 0.05 seconds before the cue when the cue is cut with the ad (template or feed **Cut matched cue audio**, and **Remove cue with ad**). Otherwise, it falls 0.05 seconds after the cue. A cue already inside a cut only joins gaps.
- **Join.** From the anchored cut, each following cut that starts within the reach of the block's end is joined: the earlier cut's end runs to the next cut's start. Cuts remain separate markers, so sponsor and category attribution is preserved, and the cut step merges them into one removed span.
- **Stops.** A block never crosses kept audio, a false-positive correction, a saved trim, a standing reviewer reject, a confident show intro or outro cue, or another ad-break or end cue. A marker held for review is a stop as well, so audio waiting on review is never cut by a block. A cut approved by hand retains its edges.
- **Learning.** Patterns are learned only from the original read. The marker retains its pre-block edges (`cue_snap.start.original`, `cue_block.original_end`), so the added audio never becomes pattern text or a fingerprint, including when you confirm the marker by hand. An edge that you edit afterward is used as you set it.

A moved start is stored as a cue snap with `block_anchor` set, so the cue reports a `snap` outcome and shows the "Cue snapped" badge. An extended end retains its earlier value in `cue_block.original_end` and the new value in `cue_block.extended_end`. A recut retains the saved block.

### Silence snap

DAI-inserted ads are usually bracketed by short silences at the splice point.
After cue snap runs, a second pass moves any remaining edge to the midpoint of
the nearest qualifying silence span. An edge already moved by cue snap is skipped.

Silence snap is per-feed (Default: off). Enable it with the **Snap cuts to
silence** toggle in Feed settings on the feed detail page. Use it on feeds with
dynamically inserted ads and audible silence gaps at the splice points, and leave
it disabled where the host pauses mid-read. The "Silence snapped" badge in the
detected-ads list shows it working.

Three tunables (silence threshold, minimum duration, and snap max distance) shape
the detector; their ranges and defaults are listed under [Ad cutting](#ad-cutting).

Two guards are always active:

- A snap that would shrink an ad below the removal minimum is reverted.
- A snap that would close the gap to a neighboring ad below the merge threshold is rejected.

## Cue types

You select a type from a fixed dropdown, so the model always sees a consistent
phrase. The type also determines which edge the cue may move:

- **Ad-break boundary (both ends)** - the same sound plays entering and leaving
  the break (Default). Snaps either edge of a detected ad.
- **Ad-break start** - snaps only an ad's start and opens a span when cue-pair
  gap-filling is enabled.
- **Ad-break end** - snaps only an ad's end and closes a span.
- **Show intro / Show outro** - the show's own open or close sound, not an ad.
  The model is told to ignore it as a boundary so it stops misreading an intro
  sting as a break. Never moves a boundary.
- **Content transition (may or may not be an ad)** - a recurring segment-break
  sound that may or may not sit next to an ad. Never cut on its own; the model is
  told that a transition happens there, not an ad boundary. With the per-feed **Snap
  to content transitions** toggle enabled, a matched transition cue may move a detected
  ad's edges like a boundary cue. Enable it only after Test on episode confirms
  the template matches accurately on this feed.

## Marking a cue

`+ Mark cue` in the feed's Audio Cue Templates panel opens an episode picker
that lists only episodes with their original audio still retained, since a cue
may sit inside a removed ad.

The mark dialog uses the same waveform as the ad editor to bracket the cue
(0.2 to 10 seconds, up to 60 for a show intro or outro). The Snap to
onset assist nudges an edge to the nearest sharp amplitude rise; disable it for a
ramped sound with no clean attack. Select a cue type, then Save, or Save and preview
to see every place the cue matches on that episode before it goes live.

## Finding cues automatically

On the episode page, expand Audio Cues and click **Find audio cues** (it requires
the episode's retained original audio). The scan decodes the whole episode in the
background, so it may take a minute on a long episode. It returns two types of
candidate:

- **Recurring stings** that repeat within the episode (the same short sound
  bracketing each break).
- **Intros and outros** shared with other episodes of the same feed.

The recurring-sting pass drops candidates that read as speech. The intro and
outro pass retains spoken candidates, since a show's open is frequently spoken. Each
candidate shows its timestamp range and a kind label, a Play button to hear only
that span, and a **Make template** button that opens the mark dialog seeded with
the candidate's bounds and a suggested type. You review and save it like any
hand-marked cue. The scan never creates a template automatically.

**Dismiss** on a candidate stores that sound's fingerprint, and every subsequent scan
in the feed suppresses matching candidates in any episode. Dismissed sounds move
to a collapsed **Dismissed** list with a per-entry Undo. Episodes scanned before a
dismissal continue to show the sound until you click **Rescan** on their results.

## Finding cues across episodes

The **Find across episodes** button in the Audio Cue Templates panel runs a
full-body cross-episode scan. Select two to five episodes from the feed; all must
have retained original audio. The first episode in the list sets the coordinate
frame: returned candidate timestamps are in that episode's timeline.

The scan fingerprints every episode in the background, which is slow for long
episodes, then reports segments that recur across the supplied episodes. Each
candidate shows its start and end in the target episode and how many supplied
episodes share it. **Make template** opens the mark dialog seeded with those
bounds, as in the per-episode flow.

API: `POST /api/v1/feeds/{slug}/cue-cross-episode-scan`. Supply `episodeIds`
(2 to 5) and poll with the same body. Returns `status` (scanning, ready, or error)
and, when ready, a `candidates` array. Pass `rescan: true` to force a fresh run.

## Managing cues

Saved cues are listed with enable checkboxes.

- Change type swaps a cue's type in place. Saving a non-ad type (intro, outro, or content transition) prompts for confirmation, since those types never cut.
- Test on episode runs every enabled cue against any episode and reports each cue's peak match score, the value to tune Template match score against in Settings.
- Threshold on a template row sets a per-template match score (0.30 to 0.99). Leave it empty to inherit the per-feed or global threshold. Values below 0.30 are rejected because noise commonly scores in the 0.33 to 0.50 range.
- Export downloads a cue as a portable file (a lossless audio clip plus a manifest) to share with another install. Import loads one back.
- On a feed that belongs to a network, Promote to network applies a cue to every show on that network. A promoted template follows the owning feed's network: it moves if that network changes, and demotes to podcast-only if the feed leaves every network.

### Optimizing the cue window

If a saved template matches inconsistently, the **Optimize window** row action
sweeps an 11x11 grid of start and end trims (0.1 s steps, up to 0.5 s each way) and
finds the window with the best mean peak-correlation score across the source
episode and up to four siblings. Results are cached per template and invalidated
whenever the window changes.

When the scan finishes, the row shows a before/after panel with the current and
proposed bounds, mean scores, and per-episode peaks. **Apply** moves the window by
re-extracting the stored audio from the retained source original. If the current
window already scores highest, the panel indicates that and skips Apply.

If the source episode's original audio has aged out, the optimizer returns a 409.
Apply also returns 409 if the original disappeared between scan and apply, and the
panel shows the error.

API: `POST /api/v1/feeds/{slug}/cue-templates/{templateId}/optimize-window`.
Returns `status` (scanning, ready, or error) and, when ready, `proposedStartS`,
`proposedEndS`, `meanPeakScore`, `baselineMeanPeakScore`, `baselineWindow`, and
`perEpisode` peak scores. Returns 409 when the source original has aged out.

To apply, send `PATCH /api/v1/cue-templates/{id}` with `sourceOffsetS`,
`durationS`, or both. Either field triggers blob re-extraction from the retained
original; returns 409 when the original is gone.

## Cue matches on an episode

When a feed has cue templates, the episode page shows where each enabled cue
matched, so you can confirm that the matcher is keying on the right sound before it
snaps boundaries.

Confirming or rejecting matches also feeds tuning. Reviewed scores sharpen the
`Suggest threshold` sweep: rejections increase the proposed floor, confirmations cap
it, and a clean gap between the two places the suggestion directly. Once a
template collects three or more rejections above the current threshold, the
templates panel shows a hint chip: **Raise threshold** when the rejections sit
just above it, **Re-capture cue** when they spread across the score range.
Verdicts tune only suggestions; they never add or remove ads.

## Settings

Settings live under Settings > Experiments > Audio Cue Detection. They are
database settings configured in the UI and at `GET/PUT /api/v1/settings`; none has
an environment variable. The group headings below match the three cards shown when
the toggle is on.

- **Enable audio cue detection** (Default: off) - master toggle. Enables
  whichever mode applies to the feed.

### Finding cues

Spots candidate cues in the audio and sets how long a cue may run.

- **Frequency band** (Default: 1500 to 8000 Hz) - the low and high edges, in Hz, of the band that the spectral
  fallback listens in. Chimes and bells usually sit between roughly 1.5 and
  8 kHz. The low edge must be below the high edge.
- **Prominence threshold** (Default: 9.0 dB) - how far above the in-band speech baseline, in dB, a
  sound must rise to count as a cue in the spectral fallback. Lower catches
  quieter cues but increases false positives.
- **Minimum confidence** (Default: 0.80) - drops cues weaker than this. The model is never shown
  a cue below 0.80 confidence, regardless of this value.
- **Capture minimum length (s)** (Default: 0.2) - shortest cue you may bracket.
- **Capture maximum length (s)** (Default: 10) - longest cue you may bracket.
- **Show-intro capture maximum (s)** (Default: 60) - longest show-intro stinger you may bracket.
- **Show-outro capture maximum (s)** (Default: 60) - longest show-outro stinger you may bracket.

### Matching templates

Scores saved cue templates against new episodes.

- **Template match score** (Default: 0.75) - the cross-correlation score that a marked template must
  reach to register on another episode (0 to 0.99). Lower catches
  more occurrences but risks false matches. Applies only to feeds with templates;
  otherwise, the spectral knobs above are used. With the default floors, a cue
  must still reach 0.80 confidence to affect a cut, so a lower value here mostly
  surfaces weaker cues in diagnostics.

  **Threshold precedence:** per-template > per-feed > global. A per-template
  value (set on the template row in the Audio Cue Templates panel) overrides the
  per-feed override (`cueTemplateScoreOverride` on the feed settings page), which
  in turn overrides this global setting. An empty value at any level means
  inherit the next level down. Two diagnostics bypass per-template values:
  typing a score threshold into `Test on episode` applies that one value to
  every template for that run, and the `Suggest threshold` sweep strips them so
  it can measure the full score distribution.

- **Voiceover attenuation (dB)** (Default: 0, off) - for a cue that is a music bed
  under a per-episode voiceover, this attenuates the 800 to 3400 Hz speech band
  during matching so the cue keys on the bed. Bass beds and high chimes are
  unaffected. Try 9 to 12 dB if a music-bed cue matches inconsistently.

### Ad cutting

Uses accepted cues to snap ad edges or build ads from cue pairs.

- **Snap confidence floor** (Default: 0.80) - minimum cue confidence required before a cue may move an ad edge. Higher values are stricter.
- **Snap lead window (s)** (Default: 10) - how far before an ad edge a cue may sit and still snap the boundary.
- **Snap lag window (s)** (Default: 4) - how far after an ad edge a cue may sit and still snap the boundary.
- **Block reach (s)** - see [Block reach](#block-reach). 0 (Default: 0) disables it.
- **Silence threshold (dBFS)** - audio quieter than this counts as silence for silence snap (-90 to -20, Default: -50). Applies only to feeds with the per-feed **Snap cuts to silence** toggle enabled. Increase it if the feed's ad-break gaps contain room tone that never drops below the default; reduce it if ordinary speech pauses count as silence.
- **Silence minimum duration (s)** - shortest quiet span that counts as silence (0.1 to 5, Default: 0.3). Increase it if short natural pauses qualify as splice silences.
- **Silence snap max distance (s)** - farthest an ad edge may move to reach a detected silence (0.25 to 10, Default: 2). Widen it if edges consistently fall more than 2 s from the real splice; a wider window risks snapping to a pause inside the ad.
- **Cue-pair confidence floor** (Default: 0.85) - minimum cue confidence required to synthesize an ad from a cue pair. Higher than the snap floor because this creates an ad rather than refining one.
- **Cue-pair minimum break (s)** (Default: 30) - shortest span between two cues that may form a synthesized ad.
- **Cue-pair maximum break (s)** (Default: 480) - longest synthesized cut, including any cue spans removed with the ad.
- **Cue-pair maximum break (fraction of episode)** (Default: 0.5) - reject a cue pair spanning more than this fraction of the episode. 0 disables it.
- **Create ads from cue pairs** (Default: off) - experimental. When two high-confidence cues bracket a plausible break that the model missed, synthesize a cue-only ad for that span. The reviewer still evaluates it. This relaxes the "cue is supporting evidence only" rule, so leave it disabled until you trust the matcher on a feed. This setting and the cue-only preset can cut audio on cue evidence that the LLM never reviewed.
- **Cut matched cue audio** (Default: off) - cuts every match of a cue template on its own, with no ad alongside it. See Cut matched audio below.

### Cut matched audio

A matched cue becomes its own marker, so a show intro, outro, or ad-break stinger
can be cut even when no ad is present. A match that overlaps an existing ad is skipped.

- **Layering:** a template value takes precedence over the feed override, and the feed
  override takes precedence over the global setting. Inheriting on a template defers to the feed.
- **Category:** show intro and show outro matches receive the intro and outro categories.
  Ad-break cue types receive the sponsor category.
- **Outcome:** the feed's category action for that category determines whether the
  marker is removed, beeped, kept, or only marked.
- **Not eligible:** content transition templates never show the option and are never cut this way.
- **Safety:** cue-only safety still applies. A template that has not proven itself
  is held for review or placed below the auto-cut floor.
- **Where to set it:** the Cut matched audio selector on each template (Inherit,
  On, Off), the per-feed override, and the global Cut matched cue audio setting.

## Cue-only preset

`cue_only` is a per-feed **Processing mode** that cuts from cue pairs and
previously learned ad patterns: the model never sees the transcript.
Fingerprint, text-pattern, and cross-fetch differential detection still run
and can cut on their own, but the LLM detection pass, the LLM boundary
reviewer, pass-2 verification, and LLM redetection are all disabled. Reprocessing
an episode with the "Re-detect ads" mode returns a 409 on a `cue_only` feed,
since there is no detection LLM call to rerun.

Enabling the mode requires at least one enabled **Ad-break start** template
and one enabled **Ad-break end** template on the feed. Until both exist, the
select disables the option, and the API rejects the PATCH with a 400. An
**Ad-break boundary (both ends)** template alone is not sufficient: with no model
reading the transcript, two boundary hits around show content could pair into a
false cut.

**Safety policy.** The per-feed **Cue-only safety** select controls how much
a new or shaky template is trusted:

- **Hold new templates for review** (`hold_new`) (Default) - a template's
  synthesized cuts are held for review until it has matched a paired
  start/end cue on 3 episodes. Holds have the `cue_template_unproven`
  reason.
- **Auto-cut at high confidence** (`auto_cut`) - synthesized cuts apply
  immediately, but a pair scoring below 0.90 confidence is still held, with
  the `cue_low_confidence` reason.

**Bootstrap workflow.** Cues can be marked only from an episode's retained
original audio, so a brand-new feed requires a few processed episodes first. Run
several episodes in **Skip ad detection** mode (or standard mode), mark the cues,
then switch the feed to `cue_only`. Importing templates exported from another
install (see Managing cues above) skips the wait.

**Drift detection.** The Audio Cue Templates panel shows each template's last
match and a "quiet" badge once it goes quiet: matched before, but zero
above-threshold matches in the feed's last 5 telemetry-recorded episodes. A
`cue_only` run also fires the `Cue Template Quiet` webhook and email event while a
previously matching enabled template remains quiet, with at most one alert per template
every 5 minutes. See [API & Webhooks > Events](api-and-webhooks.md#events).

**Transcription toggle.** The per-feed **Skip transcription** toggle (under
`cue_only`; Standard and Keep content feeds can use it with a Chapter trim
rule, see [Chapter trim](configuration.md#chapter-trim)) skips the Whisper pass
entirely. Generated chapters stop, and those episodes lose transcript search and
VTT subtitles. Publisher chapters still work: embedded ID3 chapters and linked
Podcasting 2.0 JSON chapters are remapped onto the cut audio using the cue
timestamps. Runs are labeled "(cue-only)" in the episode's run list, and also
"(no transcript)" when transcription is skipped.

## Per-feed overrides

Per-feed controls appear on the feed detail page under Feed settings:

- **Cue threshold** (`cueTemplateScoreOverride`) - per-feed match score override, 0.30 to 0.99. Empty means use the global Template match score. A per-template value takes precedence over this. The `Suggest threshold` action in Test on episode can write this override for you via its Apply to this feed button.
- **Cue tuning overrides** (collapsible) - per-feed overrides for nine advanced knobs. Empty for any field means inherit the global value:
  - **Create ads from cue pairs** (`cueCreateFromPairsOverride`) - tri-state: on, off, or inherit global.
  - **Cut matched cue audio** (`cueCutMatchesOverride`) - tri-state: on, off, or inherit global.
  - **Pair min break** (`cuePairMinBreakOverride`) - seconds.
  - **Pair max break** (`cuePairMaxBreakOverride`) - seconds.
  - **Pair max fraction** (`cuePairMaxBreakFractionOverride`) - 0 to 1.
  - **Snap confidence** (`cueSnapConfidenceOverride`) - 0 to 1.
  - **Snap lead** (`cueSnapLeadOverride`) - seconds.
  - **Snap lag** (`cueSnapLagOverride`) - seconds.
  - **Block reach** (`cueBlockReachOverride`) - seconds, 0 to 600.
- **Snap cuts to silence** (`silenceSnapEnabled`) (Default: off) - See [Silence snap](#silence-snap).
- **Snap to content transitions** (`transitionSnapEnabled`) (Default: off) - Content-transition cues may snap ad edges the same way boundary cues do.
- **Cue-only safety** (`cueOnlySafety`) - `cue_only` feeds only. `hold_new` (Default) or `auto_cut`; see Cue-only preset above.
- **Skip transcription** (`skipTranscription`) - `cue_only` feeds, or Standard and Keep content feeds with a Chapter trim pattern. See Cue-only preset above.

Overrides are set at `PATCH /api/v1/feeds/<slug>` and apply to episodes processed after the change.

## Requirements and notes

Marking a cue requires the source episode's retained original audio. `keep_original_audio` (Default: on). If you set a shorter `original_retention_days` than `retention_days`, originals age out earlier, and those episodes drop out of the cue picker even though the processed audio remains. Each template stores its own raw audio, so a saved cue continues to work after its source episode's original is gone.

The Stats page shows an Avg Audio Cues card and a Total Audio Cues figure. Both read zero until the experiment is enabled. Start with a show whose cue is clear.

## Screenshots

#### Cue templates panel
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/cue-templates-desktop.png" alt="Cue templates panel on desktop" width="500"> | <img src="screenshots/cue-templates-mobile.png" alt="Cue templates panel on a phone" width="200"> |

#### Marking a cue
| Desktop |
|---------|
| <img src="screenshots/cue-editor-desktop.png" alt="Marking a cue in the ad editor on desktop" width="500"> |

#### Cue matches on an episode
| Desktop | Mobile |
|---------|--------|
| <img src="screenshots/cue-matches-desktop.png" alt="Cue matches for an episode on desktop" width="500"> | <img src="screenshots/cue-matches-mobile.png" alt="Cue matches on an episode on a phone" width="200"> |

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
