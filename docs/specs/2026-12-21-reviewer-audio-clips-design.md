# Reviewer audio clips: Design

Issue #1255. Status: built. Builds on the Ad Reviewer stage
(`src/ad_reviewer.py`).

## Intent

The reviewer determines from text alone whether a candidate is an ad and where
its edges are. Some evidence exists only in the sound: a sung lyric
mis-transcribed just before a promo, so the end of a theme song is cut; an
untranscribed trailer over a music bed that the reviewer sees as a 30 s gap
alongside a 3 s ident; a music-only section that pulls a cut into program
audio. When the review model can take audio, MinusPod attaches a short clip of
the candidate to the request.

## Decided by the maintainer

- MinusPod builds this itself, in its own PR after 2.105.3.
- Capability is probed: MinusPod sends the configured reviewer provider and
  model a real, tiny audio request. There is no static model allowlist.
- Any failure falls back to today's text-only review. A review is never
  failed or skipped because of audio, and an audio failure never fails the
  episode's pipeline run.
- An audio failure is logged at ERROR, and the affected segment shows a note
  in the UI that audio review failed and the text-only review was used.
- Off by default. Audio leaves the instance; today only transcript text does.

## Goals and non-goals

- Goals: a clip per reviewed candidate, cut from the original audio; a probe
  that proves the model hears it; bounded bytes, tokens, and ffmpeg runs.
- Out of scope: audio for the detection stage, whole-episode audio, a native
  Gemini client, music detection, and any change to the verdict schema.

## Current behavior

| Fact | Where |
|---|---|
| One LLM call per candidate; a thread pool sized by `ad_reviewer_parallel_ads` (1 to 32) | `_review_inner` `src/ad_reviewer.py:1595`, `_run_review_batch` `:1845`, `_review_single` `:1889` |
| The prompt is text only: descriptions, cues, policy, transcript 60 s either side with gap lines, boundary word timings | `_build_user_prompt` `:2461` |
| The call passes `prompt=` and a JSON schema via `call_llm_for_window` | `:1926`, `src/utils/llm_call.py:1155` |
| `call_llm` hard-codes one text message | `src/utils/llm_call.py:918` |
| Token reservation counts `len(str(content)) // CHARS_PER_TOKEN` | `_reserved_tokens`, `src/utils/llm_call.py:234` |
| `_log_messages` already accepts list content and logs only text parts | `src/llm_client.py:781` |
| Failover can change the live route between calls | `_live_route` `src/ad_reviewer.py:1474`, `live_route_from` `src/llm_route.py:296` |
| Cost is tokens times a `ModelRate` (input, output, cache read); no audio rate | `src/database/stats.py:201` |
| Reusable clip code: mp3 slice and temp-file cleanup | `_slice_to_mp3` `src/api/patterns_audio.py:281` |
| Pass 1 runs at `processing.py:940` where the downloaded audio path is in scope, but `_run_ad_reviewer` (`review.py:822`) takes no audio argument today | New parameter needed |

## Approaches considered

| Approach | Verdict |
|---|---|
| Static allowlist of audio models | Rejected: goes stale, and endpoints behind one base URL differ |
| Probe with a real request (chosen) | Detects what the configured route does today |
| Always try audio, fall back on error | Rejected: a model that silently ignores the part would pass as "audio used" |
| Send the whole episode | Rejected: size, cost, and privacy |
| Local audio analysis instead of a model | Out of scope (music detection) |

## Design

### 1. Probe

- Payload: four synthesized clips of one spoken word each (APPLE, RIVER,
  WINDOW, GARDEN), mono 32 kbps MP3 of about 1.5 s, made with a speech
  synthesizer so no third-party audio is included. Prompt: "Which word is
  spoken in this audio clip: APPLE, RIVER, WINDOW or GARDEN? Answer with that
  one word." Each probe sends three clips with three different words, chosen at
  random, and requires all three answers to be right. A wrong answer starts one
  more round of three, and deaf is stored only when both rounds have a wrong
  answer. A model that ignores the part or gives the same word every time cannot
  pass. The first probe asked for SILENT or TONE, but audio models reported sound
  in silent clips, so models that hear were stored as deaf. Results stored by that
  probe are discarded. Answers are parsed leniently: case and punctuation are
  ignored, and an answer that contains exactly one of the four words counts. The
  probe allows 2048 output tokens so a thinking model can finish. Beep
  counting was dropped because models that transcribe speech word for word
  miscounted pure beeps.
- Outcomes:

| Outcome | Meaning | Cached |
|---|---|---|
| `heard` | Accepted and all three answers right | Yes |
| `deaf` | Accepted, and a wrong answer in both of two rounds | Yes, treated as unsupported |
| `rejected` | 4xx naming the audio or content part | Yes |
| `error` | Timeout, 5xx, 429, network, auth, or an answer that names none or several of the test words | No, shown as unknown, retried next trigger |

- A provider with no audio encoder (see section 2) is `rejected` without a
  network call.
- Runs on: enabling the setting, a change of reviewer provider, base URL, or
  model, the Test action, and lazily before the first use after a restart.
  Never per episode.
- Stored in the settings table as one JSON value, keyed by provider, base URL,
  and model, with `checkedAt` and a 7-day TTL (1 day for `deaf`), after which the next use
  re-probes. Cost: three clips of about 1.5 s each per round, at most two rounds, a few hundred input
  tokens, billed as normal input.
- Runtime: a real call rejected with a 4xx naming the audio part is retried
  once as text only, the key is marked `rejected`, and subsequent candidates in the
  run go text only. A 5xx or timeout goes through the existing retry path and
  leaves the capability unchanged.

### 2. Message representation

`call_llm` gains `audio: AudioClip | None` (bytes, format, start, end). The
message builder at `llm_call.py:918` remains the single place where content is built;
the client turns `audio` into parts.

| Provider | Encoding |
|---|---|
| openai-compatible, openrouter | Content list: text part plus `{"type": "input_audio", "input_audio": {"data": <base64>, "format": "mp3"}}` |
| anthropic, ollama, typesafe, systemone-compatible, Claude Code wrapper | No encoder; the probe is skipped and reports `rejected` |
| Native Gemini | Not built; reached via the two rows above |

Capability is looked up per call against the live route from
`live_route_from`, so a failover to a route without audio sends text only.

### 3. Clip extraction

- Source: the original audio, in original coordinates. Pass 1 receives the path
  via the new `_run_ad_reviewer` argument; with no original (pass 2 after
  it was discarded) the call is text only.
- Window: span start minus padding to span end plus padding, default 30 s,
  clamped to the file.
- Cap: 150 s per clip. A longer candidate sends two clips, the first 30 s and
  last 30 s of the span, each with its padding. Reason: the questions are
  about the edges, and one downsampled long clip would blur the exact cue that
  motivated the feature.
- Encoding: mp3, mono, 32 kbps, 16 kHz, about 240 KB per minute (the 150 s cap
  is about 0.6 MB). Chosen over WAV (about 1.9 MB per minute) to keep the
  request small; speech and music cues survive at this rate.
- Reuse the `_slice_to_mp3` pattern (`tracked_run`, `SAFE_MEDIA_INPUT_ARGS`,
  `mkstemp` removed in `finally`), moved to a shared helper with the bitrate
  as an argument.
- A semaphore caps concurrent ffmpeg runs at 4 and bytes in flight at 8 MB,
  whatever `ad_reviewer_parallel_ads` is.

### 4. Prompt

A short paragraph is appended when a clip is attached: the clip's range in
episode seconds, that every timestamp in the answer remains in episode seconds,
and that audio outranks the transcript where they disagree about what is
audible, while the transcript takes precedence on wording. The verdict schema is
unchanged. This is an LLM prompt literal: run `reviewer_calibration`
(`src/tools/reviewer_calibration.py`) and the reviewer benchmark with and
without the paragraph before release.

### 5. Tokens and cost

- `_reserved_tokens` skips the audio part and adds `ceil(seconds * 32)`
  tokens as a duration estimate (assumption: 32 tokens per second, to be
  verified against the first model tested).
- Cost uses provider-reported cost when present; otherwise, audio tokens bill
  as plain input tokens, which may under- or over-state a model with a
  separate audio rate. The Stats section notes this once.
- Cap per episode: 1800 s of audio (constant, not a setting). Past it, subsequent
  candidates go text only, logged once.

### 6. Settings, API and UI

| Setting | Default | Range | API field |
|---|---|---|---|
| `reviewer_audio_enabled` | false | bool | `reviewerAudioEnabled` |
| `reviewer_audio_padding_seconds` | 30 | 5 to 60 | `reviewerAudioPaddingSeconds` |

- Env aliases follow the existing names; both go through the same touchpoints
  as `reviewer_reasoning_level`: `.env.example`, `src/config.py`,
  `src/config_transfer.py`, `scripts/demo/export_allowlist.py`,
  `openapi.yaml`, `frontend/src/api/types.ts`, fixtures,
  `docs/configuration.md`, and `docs/environment-variables.md`.
- `GET /api/v1/settings` includes a read-only `reviewerAudioProbe` object:
  `state` (`heard`, `rejected`, `deaf`, `error`, `untested`), `checkedAt`,
  `provider`, `model`, and `message` (the provider's error text, redacted).
- `POST /api/v1/settings/reviewer-audio/test` runs the probe and returns the
  same object. It is documented in `openapi.yaml` and `docs/api-and-webhooks.md`
  and covered by the conformance and registry tests.
- UI: in `AdReviewerSection.tsx`, a switch, a padding field, and a "Test audio
  support" button modeled on the Test connection control in
  `AudiobookshelfSyncSection.tsx`, using the existing `btnBase` recipes and
  `touchTarget` from `design-guide/UI-CONTRACT.md`. The state shows as text
  with the provider message under it. The Test button is disabled when
  there are unsaved changes, as in that section. No new component.

### 7. Observability

One INFO line per review call: `audio=attached clip=<start>-<end>s bytes=<n>`
or `audio=none reason=<disabled|unsupported|no_original|episode_cap|extract_failed|rejected_at_runtime>`.
One per-episode summary line: clips sent, seconds, bytes, text-only fallbacks.

Failures are separate from expected text-only reviews. `disabled`,
`unsupported`, `no_original`, and `episode_cap` remain at INFO. `extract_failed`,
`rejected_at_runtime`, and any provider error on a call that included audio are
logged at ERROR with the episode, the segment bounds, and the redacted
provider message. Every such failure is caught inside the review step: the
call is repeated text only, and the run continues.

The marker stores the outcome as `audioReview` (`used`, `failed`, or absent)
with a short reason. The episode detail shows a note on a segment whose audio
review failed. A segment reviewed without audio for an expected reason shows
nothing.

### 8. Privacy and docs

Off by default. The switch's help text states that enabling it sends audio
excerpts of candidate ads to the configured LLM provider. A new section "What
is sent to the LLM provider" in `docs/llm-providers.md` lists transcript text,
episode metadata, and, with this switch on, audio clips; it links from the
settings help.

### 9. Phasing

| Phase | Scope |
|---|---|
| 1 | Pass 1 reviewer, openai-compatible and OpenRouter encoding, probe, settings, API, UI, docs |
| 2 | Pass 2 and held spans (`_apply_pass2_reviewer`, `_review_held_spans`), using `resolve_retained_original` |

## Testing

- Unit, fake provider: each probe outcome, the runtime 4xx retry-as-text,
  a 5xx leaving capability unchanged, failover to a route without audio, cache
  TTL and key change.
- Encoder tests per provider, including "no encoder, no network call".
- Extraction on generated audio: clamping, the 150 s cap and two-clip split,
  temp-file removal, semaphore bound, and no original.
- Budget: reservation excludes the audio part; the episode cap.
- Settings registry, stage tunables API, config transfer, OpenAPI
  conformance; vitest for the section; a Playwright contract at the widths in
  UI-CONTRACT.md with a coarse pointer.
- By hand before release: a real audio-capable model via OpenRouter and
  one openai-compatible endpoint, and one model known not to take audio, on an
  episode with a sung-lyric case.

## Risks and open questions

1. Token rate per second of audio varies by model. Recommended: use the
   duration estimate above, label cost approximate, and revisit once the
   first model is measured.
2. The probe costs billable tokens on a paid route.
   Recommended: accept; three tiny calls per round, at most two rounds, and a 7-day TTL (1 day for deaf).
3. Reviewer calibration may shift with the prompt paragraph. Recommended: gate
   the release on the calibration replay, not on feel.
4. The per-episode cap of 1800 s may be too low for a very long episode.
   Recommended: ship the constant and promote it to a setting only on request.
