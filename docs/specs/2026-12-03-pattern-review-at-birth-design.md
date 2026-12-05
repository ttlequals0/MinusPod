# Pattern review at birth: design

A learned text pattern is only as good as the span it was cut from. Pattern
Cleanup can already read a learned pattern with an LLM and propose a trim or a
split, but only after the pattern exists, only on its schedule, and only for
approval. This spec moves the same review to the moment a pattern is learned.

## Problem

Three shapes of learned pattern later cut show content on a Swedish feed:

- **Host words at an edge.** The learned text opens with the host's last words
  before the break, or ends with the first words after it. Word-timed learning
  (`_segments_for_pattern_learning`) clips edge segments to the span, but the
  span itself can start a few words early.
- **Two advertisers in one pattern.** A confirmed span held the host's last
  words, sponsor A's read and sponsor B's read. One pattern was created with A's
  intro and B's outro, and an `avg_duration` covering both.
- **No splitting on non-English feeds.** `AD_TRANSITION_PHRASES`, `HANDOFF_RE`
  and `split_template_text` are English. The two-advertiser span above took
  `create_patterns_from_ad`'s fast path, because no English transition phrase,
  no merge member and no registered second brand marked it.

Running cleanup's per-pattern review on those patterns afterwards gave the
right answer: a split into A and B with the host words in neither piece, and
trims of 5 to 6 trailing host words on two others. Two details of cleanup's
contract got in the way. The split came back with `contaminated` false, and had
any piece failed validation cleanup would have stored no suggestion at all. The
trims sat at `TRIM_MIN_WORDS = 5`; a shorter trim is silently turned into keep.

## Decision

Off by default. With `pattern_review_at_birth_enabled` on, pipeline learning
reviews every candidate piece with cleanup's review before it is stored, and
learns only what the review keeps, trims or splits off.

### Where

Inside `TextPatternMatcher.create_patterns_from_ad`, after the word-timed
learning units are built, for every piece the method would hand to
`create_pattern_from_ad`: the fast path's whole span (or a member's trimmed
piece), the no-divider fallback, and each piece of the split path. A piece
`create_pattern_from_ad`'s learning gates decline as it is (sponsor label,
duration, text length, transition phrases, a second brand, brand reads, brand
evidence; `TextPatternMatcher._vetted_for_learning`, the same function
`create_pattern_from_ad` calls) is not sent and not learned. Review on
therefore learns a subset of review off: a trim or split never makes a
declined candidate learnable, for example a span over the duration ceiling
that no divider splits. The
deterministic planner (`build_split_candidates`, `trim_piece_to_read`) runs
first and unchanged; the review sees what it produced.

One shared function, `pattern_birth_review.review_candidate`, takes the
candidate text, its transcript context and the sponsor and category on record,
and returns the reviewed pieces or a decline reason. It is built on cleanup's
code, not a copy of it:

- the call is `pattern_cleanup.request_review`, the body of `review_pattern`
  factored out, so the system prompt (the editable `pattern_cleanup_prompt`),
  the user prompt, `REVIEW_SCHEMA` and JSON extraction are cleanup's;
- the answer goes through `validate_review` with its locator (`_locate`), piece
  checks (`_validate_pieces`), sponsor checks and confidence floor;
- the context is cleanup's format: the candidate marked `[[ ]]` inside up to
  `CONTEXT_SECONDS` of transcript on each side.

### What the review decides

| Verdict | At birth |
|---|---|
| keep (optionally with a sponsor correction) | learn the candidate as it is, over its own span |
| trim | learn the kept text |
| split | learn each piece on its own |
| any action with `contaminated` true (cleanup only flags such a pattern) | learn nothing |
| any validation failure: unlocatable text, overlapping pieces, a piece not naming its sponsor, invalid or low confidence | learn nothing |
| not JSON, call failed, rate limited, route unavailable | learn nothing |

The trim floor is zero at birth (`validate_review(..., trim_min_words=0,
trim_min_fraction=0.0)`), so a two-word lead-in counts. Cleanup's floor stays
as it is: there a small trim costs an operator's attention; at birth it costs
nothing.

A reviewer's sponsor name never names a kept or trimmed candidate: it keeps
the recorded sponsor, so the name-count gate judges it as learning without
review would. A split piece is learned under whichever of the two names the
brand matcher (`count_brand_occurrences`, registry aliases included) finds more
often in the piece's text, with ties going to the recorded sponsor, and the
reviewer's name only when it also passes the sponsor gates
`learn_from_detections` applies to the recorded one
(`sponsor_service.learning_sponsor_blocked`: not a strict prefix of a registry
name, not an unknown single word under 6 characters)
(`pattern_birth_review.piece_sponsor`). The learning gates judge a piece by its
sponsor's mentions, so a variant spelling or a wider brand name from the
reviewer would otherwise decline a piece the recorded sponsor carries. A split
piece for another advertiser, where the recorded sponsor is not read, keeps the
reviewer's name. Cleanup's own rename suggestions are unchanged.

A reviewer's category is never applied at birth. The category picks the feed's
action for every later match (`keep_rules`), so a correction from `self_promo`
to `sponsor` could turn a kept read into a cut one; in scheduled cleanup the
same correction is a suggestion that needs approval. The recorded category is
stored, and a pattern whose review proposed another category or sponsor is not
stamped reviewed (see Cleanup interplay), so cleanup still offers the
correction.

A decline never falls back to the unreviewed text. Each piece that survives
still passes every learning gate of `create_pattern_from_ad` (sponsor, duration, length, transitions, second
brand, brand read, brand evidence, near-duplicate).

### Timing

A trimmed or split-off piece takes its start and end from the learning units it
begins and ends on: the text is located inside the word-timed units, so each
pattern's `avg_duration` and audio fingerprint cover its own read. If a piece
edge falls inside an untimed unit (a whole segment without word times), the
piece is declined, as the split path already declines a divider that crosses
untimed speech. An edge may leave off a unit's trailing or leading punctuation
(the model's text ends "dot com" where the transcript has "com."): the unit's
time is used. A keep uses the candidate's own span, as today.

### Hard dividers

Merge members and measured DAI cuts are recorded facts, not transcript
guesses. `build_split_candidates(..., with_source=True)` tags each divider with
its source; a trimmed or split-off piece that crosses a `member` or `cut`
divider is declined, and the other pieces of the same answer are still learned.
The model can move a read's edges inside those dividers, never across one. A
keep is not checked: it learns the span learning without review would, and the
planner already decided not to divide it (for example two overlapping members
of one sponsor's read). When a transcript divider and a hard one fall within
`MIN_AD_DURATION` of each other, the editor keeps one candidate at the first
one's time; it carries the hard source and, as `hard_time`, the hard divider's
own time, which is what a reviewed piece may not cross.

### Route, setting and ledger

The review uses the pattern cleanup route and model (`resolve_route
('pattern_cleanup')`, `pattern_cleanup_provider`, `pattern_cleanup_model`,
failover state applied to the route). Each review is one request:
`call_llm(..., single_dispatch=True)` skips the retry loop, the two fixed
re-dispatches, the standby dispatch and the reduced-reasoning retry an
exhausted output budget normally earns (it also forces `max_retries` to 0, so
nothing waits), and the timeout is the route's, capped at 60 s
(`pattern_birth_review.TIMEOUT_SECONDS`). A reasoning model that spends the
whole 4096-token budget before answering is therefore a failed call and stops
the run's remaining reviews. In a 277-call trial with `openai/gpt-6.1-terra`
the largest answer used 1045 output tokens (709 of them reasoning), so the
retry is left out rather than bounded. A decline only defers
learning, and a retry ladder would hold the episode. After the first failed or
rate-limited call, or an answer that is not JSON, the remaining candidates of
the same processing run are declined without a call
(`RunContext.birth_review_failure`), as scheduled cleanup stops after
consecutive call errors. The next run tries again. A rate-limited call records
the provider's hold with `hold_queue_for_provider_limit`, as chapter generation
does, so the next episode waits for the reset. A cancel or lost ownership of
the run raised during the call is not swallowed, and processing checks the
publication owner again after learning, before the processed file is moved
into place. No new phase is added. A System One or other route
`ensure_cleanup_supported` rejects counts as off, as do provider `none` and the
setting being false: learning then behaves exactly as before.

`pattern_review_at_birth_enabled` (bool, default false) is in the settings
registry, the `GET /settings` payload (`patternReviewAtBirthEnabled`), the
pattern cleanup settings route (`reviewAtBirth` on `GET /patterns/cleanup` and
`PUT /settings/pattern-cleanup`), config export and import, and the Pattern
cleanup card in Settings.

Usage rows carry `phase_key = 'pattern_review_at_birth'` with `route_phase =
'pattern_cleanup'`, and are billed to the episode being processed. They show up
in the per-phase usage breakdown and the episode's run, not in the Pattern
Cleanup section of Stats, which counts cleanup runs.

### Callers

`create_patterns_from_ad` gains `llm_review=False`. Only the pipeline's
learning callers pass `True`: `AdDetector._create_pattern_and_fingerprint`
(from `learn_from_detections`) and `PatternService.record_verification_misses`.
Confirm and adjust (`api/patterns._learn_new_patterns`) keep the default, so no
model call ever runs inside a web request.

### Cleanup interplay

A pattern created from reviewed text is stamped cleanup-reviewed
(`stamp_pattern_cleanup_reviewed` with `review_hash` of its stored text,
sponsor and category) when it is stored as the review answered. Scheduled
cleanup does not send it to the model again until one of those changes; its
statistics checks still run. A pattern whose review proposed a category or a
sponsor that was not applied is left unstamped, and a near-duplicate that was
reused instead is never stamped by the review.

## Alternatives

- **A second review with its own quote contract and prompt.** The first draft
  asked the model for boundary quotes and added a prompt setting and an
  off/shadow/on mode. Cleanup's prompt, locator and validators already answer
  the question and are tested against real answers; a second contract would
  drift from them.
- **Review only spans the planner flags as contaminated.** The two-advertiser
  case was not flagged; it took the fast path. The model has to see every
  candidate.
- **Let the model replace the planner.** Merge members and DAI cuts are
  measured. The planner stays, and the model works inside its dividers.
- **Fall back to the unreviewed text when the call fails.** That makes the
  setting's effect depend on provider uptime. A missed pattern is the safer
  mistake: the episode's cuts are unchanged and the ad can be learned next time.
- **Rely on scheduled cleanup.** It runs after the damage, on a schedule, and
  needs approval for every change. It still complements this step for patterns
  learned before it was on, and for ones created while it was off.
- **Review confirm and adjust too.** A confirm can mark several ads in one
  request, and the call can block for minutes on retries. A deferred job for
  those paths is a separate change.
- **A shadow mode in the product.** A third setting value for something an
  offline replay through `review_candidate` can measure.

## Risks

- **Fewer patterns.** Every decline (strict locator, a piece that does not name
  its sponsor, a failed call) means no pattern from that candidate. A missed
  ad is the safer mistake than cut show content, and the detection or
  correction is still recorded.
- **The model splits one read in two or drops its opening line.** The effect is
  a pattern that starts late or is missing, never a wider cut: every piece is a
  slice of a candidate the learning gates already accept as it is.
- **Less text, not always fewer rows.** The subset holds for learned text and
  spans. A split-off piece for another advertiser is stored under the
  reviewer's name, which creates that sponsor (after the sponsor gates), and a
  trimmed text that falls below the near-duplicate threshold is inserted where
  the untrimmed one would only have credited an existing pattern. A narrower
  template is easier to match than the wide one it replaces, but every match
  still lies inside a read the gates accepted.
- **Cost and latency.** One call per learning candidate that passes the
  learning gates, inside the episode's processing slot. On a feed with daily
  episodes that is a handful of calls a day. A candidate that is then reused as
  a near-duplicate, or whose pieces the gates decline, still costs its call.
- **The prompt is cleanup's.** An operator who edits the Pattern Cleanup prompt
  changes both. The user prompt still says "pattern text"; the model is not
  told the text is a candidate.
- **Rate limits.** A rate-limited review declines the candidate rather than
  holding the episode, and records the provider hold for the next one, so a
  provider outage stops learning for the rest of the run (logged at INFO per
  candidate).
- **Hung provider.** A review waits at most 60 s before the run's remaining
  candidates are declined, once per episode while the provider stays down.

## Evaluation

The unit tests in `tests/unit/test_pattern_review_at_birth.py` pin the
decisions above with a fake model.
