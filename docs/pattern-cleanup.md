# Pattern Cleanup

[< Docs index](README.md) | [Project README](../README.md)

---

Pattern Cleanup (Default: off) suggests changes, and a suggestion changes a pattern only after you approve it, except a split or text-only trim on a new pattern when [Fix new patterns automatically](#fix-new-patterns-automatically) is enabled.

## Contents

- [What it does](#what-it-does)
- [Scope: learned patterns only](#scope-learned-patterns-only)
- [Review a chosen set](#review-a-chosen-set)
- [Schedule and model choice](#schedule-and-model-choice)
- [Fix new patterns automatically](#fix-new-patterns-automatically)
- [How suggestions are produced](#how-suggestions-are-produced)
- [Suggestion kinds](#suggestion-kinds)
- [Sponsor names](#sponsor-names)
- [Approve, reject, undo](#approve-reject-undo)
- [Force recheck](#force-recheck)
- [Statistics](#statistics)
- [API](#api)
- [Settings reference](#settings-reference)

Watch the learned patterns list, one pattern's detail and edit forms with a category set and saved, a Pattern Cleanup run from Run now to approve and undo, and the cleanup ledger on a phone. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/04423e62-b065-4207-bafa-ca0f97fce0d9

## What it does

A learned pattern is captured directly from a transcript. It frequently includes host banter or show content stitched onto the sponsor read, or merges two sponsors read back to back. Pattern Cleanup runs an LLM over your learned pattern library and proposes trims, splits, sponsor renames, category corrections, or retirement for patterns that have stopped matching.

Review suggestions in the Cleanup tab on the Patterns page. An approved change preserves the pattern's prior state, so it can be undone later. The pipeline does not read a suggestion before you act on it.

## Scope: Learned patterns only

Pattern Cleanup reviews only patterns where `created_by = 'auto'`, `source` is not `community` (local, imported, or sponsorblock), and the pattern is active, meaning patterns that MinusPod learned from your episodes. Scheduled and Run now runs never touch AdSieve patterns or manually created patterns. A run on a chosen set is the one exception, described next.

### Review a chosen set

The AdSieve review step can send a chosen set of patterns to cleanup first (Review with cleanup first). A run started with `patternIds` reviews exactly those patterns, up to 1000 in one request.

- It skips the statistics checks and the sponsor review, and ignores the review stamp, so an unchanged pattern is reviewed again.
- It accepts your own patterns and AdSieve patterns that you have edited. An unedited AdSieve pattern is rejected with `not_edited`.
- You approve, reject, and undo these suggestions like any other. Approving one changes only your edited copy.

See [AdSieve (Beta)](adsieve.md#submitting-your-own-patterns).

Up to 50 patterns run as a single run. More are cleaned by a single background worker in consecutive runs of 50, each a separate `manual` run in the history. The request is one use of the 6 per hour limit. Like Run now, these runs do not pause for episodes.

- The worker waits up to 30 minutes between batches for a scheduled run or a new-patterns pass to release the lock, then stops with the reason `lock_timeout`.
- A batch that ends failed (three failed calls in a row, or a rate limit) stops the rest. What was cleaned remains.
- A server restart mid-selection stops the remaining batches with the reason `interrupted`. They are not resumed.
- `GET /patterns/cleanup` returns progress in the `selection` block. The block contains the state, batches and patterns done out of the total, the current run, the stop reason (`run_failed`, `lock_timeout`, `llm_disabled`, `interrupted`, or `error`), and the error text. Credentials and URL secrets are redacted from the error text.

## Schedule and model choice

Settings > Detection > Pattern cleanup includes:

- **Enable scheduled cleanup** (Default: off) - enables or disables the cron schedule. Run now works either way.
- **Schedule** - a 5-field cron expression, interpreted as UTC (Default: `0 4 * * 0`, weekly, Sunday 04:00).
- **Cleanup Provider** / **Cleanup Model** - which credential slot and model review the patterns. Left blank, both inherit the detection stage's slot and model. A System One route is not supported: enabling cleanup or starting a run is blocked until you choose a chat provider and model. A higher-quality model than your everyday detection model is recommended, since cleanup runs rarely.
- **Patterns per run** - how many patterns a single run sends to the model, 1 to 200 (Default: 25). Patterns never reviewed go first, then patterns whose reviews failed. Statistics checks cover all active learned patterns without model calls.
- **Retire after (days unused)** - how long without a match before cleanup suggests retiring a pattern, 7 to 3650 days (Default: 90).

Save configuration changes before starting a run. Run now and Force recheck
all use the saved provider, model, and batch size.

- Enabling the schedule never starts a run immediately. The next run waits for the first cron slot, and the Last run time is unchanged.
- **Run now** always starts a run immediately, subject to the lock.
- A run is queued in the background, and the API call returns immediately. The Settings card updates the last-run line (reviewed, suggested, skipped, and any error) when it finishes.
- Only one run can hold the lock at a time. Starting another returns an in-progress error.

Cleanup follows the selected provider's failover state between model calls.
Canceling failover or recovering the original provider takes effect on the
next review. The failover provider uses its detection model for cleanup. A failed cleanup call is never retried on the failover provider and never switches ad detection to it.
Run-history `model`, `provider`, and `credentialSlot` describe the route configured
at the start. Request usage records show the provider actually called, including
failover retries.

## Fix new patterns automatically

The **Fix new patterns automatically** switch (Default: off) in the Pattern cleanup settings (`autoApplyNew`) reviews each text pattern after the episode that learned it. It applies a trim or split without waiting for you. It takes effect only when **Enable scheduled cleanup** is also enabled. It uses the same provider, model, and prompt. Turning either switch off preserves the saved value of the other and stops new patterns from being queued.

- **What is queued**: a text pattern newly inserted while an episode is processed, from detection or from a verification miss, while both switches are on. Not queued: a pattern that reuses an existing near-duplicate, one created from a correction or by hand, and an AdSieve pattern. Episode processing only marks the new row; it never calls the model or waits. Nothing is queued when the LLM provider is `none` or the cleanup route is unsupported. Turning either switch off empties the queue within about a minute, and turning it back on does not requeue earlier patterns.
- **When the pass runs**: in the background, only while no episode is processing, oldest pattern first, at most **Patterns per run** patterns per pass. If an episode starts mid-pass, the pass stops after the pattern in hand, and the rest remain queued. It requires a supported chat provider and model.
- **Applied automatically**: a split, a trim that changes the text alone, and the naming of a sponsorless pattern when the proposed sponsor is already in your sponsor list. A trim counts at any size here, so removing a single word qualifies. A normal run still ignores a trim of fewer than 5 words and less than 10%.
- **Left for you to approve**:
  - A trim that also corrects the sponsor or category.
  - A split that changes a piece's category.
  - A split that names a piece's sponsor that the learning sponsor checks would reject (an unknown single short word, or a strict prefix of a registered sponsor).
  - Any other rename, a category change, retire and flag suggestions, and a contaminated verdict.
  - Any verdict on a pattern that has another pending suggestion, because approving one suggestion drops the others on that pattern.
  - A trim or split also waits when its edges cannot be placed from word times (see Audio). It also waits when a piece would cross a merge or measured ad-insertion boundary recorded when the pattern was learned. A missing or unreadable record counts as unknown, so the suggestion waits.
- **Undo**: an automatic change appears under Approved in the cleanup history with `applied.auto` set to `true` in its stored result, and Undo restores the pattern as usual. A suggestion that you approve yourself has no `auto` key.
- **Audio**: each piece takes its start and end from the words it starts and ends on. The words come from the source episode's word-timed segments (a segment with no word times counts as one unit). A trim rebuilds the pattern's fingerprint over those words and fits the stored duration, and each split child receives a fingerprint and duration of its own, with no overlap. If the word-timed segments are gone, or an edge cannot be placed (it splits a word), the suggestion waits for you, and nothing is guessed. With no retained original, or a failed rebuild, the old fingerprint is disabled so it never matches the removed text. Undo restores it.
- **Matching**: a pattern waiting for its review (`cleanup_queued` in the patterns API) shows a "Waiting for review" badge on the Patterns page (cards, table, and detail dialog). Its audio section disables adding audio from a source. It does not match by text or audio, is not promoted to a wider scope, is not offered for AdSieve sharing, and does not count as a known sponsor. Normal detection still finds the ad, as before the pattern existed. It still counts for the duplicate check, so several episodes in a backlog learn it once.
  - It matches again once it leaves the queue. That happens when it is kept, trimmed, split (the parent is disabled and the children are never queued), or parked after three unusable answers. It also happens when the queue is emptied because the feature was switched off, the LLM provider became `none`, or the cleanup route became unsupported.
  - A failed model call keeps it queued, so a cleanup provider outage delays new patterns while detection is unaffected.
  - A pattern waits at most 24 hours. It is then released unreviewed, matches like a pattern learned with the feature disabled, and scheduled cleanup reviews it later.
- **Failures**: when the model call fails or the provider rate limits, the pass stops, and the pattern remains queued. The next pass starts at least 10 minutes after the failed one began. An unusable answer, or a failure after the model answered, counts as a failed review as in any run. After three in a row, the pattern leaves the queue and is parked until you force a recheck. A suggestion that can no longer be applied (the pattern changed, for example) is logged and left unchanged.
- **Episodes take priority.** Cleanup sends one request per pattern without retries or failover. A failed request leaves the queue and provider unchanged. It counts toward the minute limit and uses a daily slot only if it returned output.
- If an episode starts during a call, the call has up to 60 seconds to finish. A timeout counts as a failure. Audio rebuilds finish normally. The next pass applies any pending trim or split without another call.
- **Running episodes**: an episode already being processed retains the patterns it loaded. The next episode uses the changed patterns.

These passes are recorded as runs with the trigger `new_patterns`. They are excluded from the run list, `lastRun`, `lastSummary`, and the weekly schedule; `GET /patterns/cleanup/runs?trigger=new_patterns` lists them.

## How suggestions are produced

Each run checks active learned patterns for three conditions without calling the model:

- **Retire**: the pattern has had no match in longer than the configured unused-days window (or never matched). The pattern is also old enough not to be a freshly learned pattern waiting for its first match.
- **Flag**: the pattern already has a high false-positive rate relative to its confirmations.
- **Unnamed sponsor**: the pattern has a sponsor, but neither its name nor an alias appears in its text, and no domain or promo code in the text supports the name.

A false-positive flag requires at least two false positives and at least as
many false positives as confirmations. These checks continue after the model
has reviewed unchanged text and sponsor, and still work when the model is unavailable.

Rejecting a statistical suggestion acknowledges that evidence: the same
inactivity period, false-positive count, or sponsor and text pairing is not proposed again. These produce a new suggestion:

- A new false positive.
- A new match followed by another unused period.
- Changed pattern text, retirement threshold, or sponsor.

Improving confirmation counts alone does not repeat a dismissed false-positive flag.

For patterns due for model review, the run then prompts the model to review the text.
When the source episode still has its original transcript, the prompt includes
about 45 seconds of transcript on each side of the pattern, with the pattern's
span marked, and saves that context with the suggestion. Without a retained
transcript, the model works from the pattern text alone.

The model's answer goes through a validation gate before anything is stored:

- Any text it proposes keeping must be a close match to a real contiguous slice of the original pattern text (a near-substring; similar wording does not qualify).
- A trim must remove at least 5 words or 10% of the original. A smaller trim is ignored, but a valid sponsor correction can still become a rename suggestion.
- A split's pieces must not overlap, and each piece must mention its own sponsor.
- A trim must keep the recorded sponsor when the original text names it. If the sponsor is absent or unknown, it must retain a name from the sponsor list. A combined trim and sponsor correction can instead use the validated new sponsor in the retained text.
- A rename must name a sponsor that is both present in the text and a valid sponsor name. The podcast's own title or slug is never accepted as a sponsor.
- A trim may include a sponsor correction in the same proposal. The corrected sponsor must occur in the retained text; approval and undo apply both changes together.
- A category correction must use one of the existing segment categories. Split pieces may receive separate categories.
- Confidence must be a finite number from 0 to 1. Confidence below 0.5 is dropped.

A pattern is parked after three failed reviews in a row across runs, whether the gate rejected the answer or the call failed. Subsequent runs skip it until you force a recheck. A failed pattern moves to the back of the queue. Three failed review calls in a row within one run stop that run as failed, which usually means the provider or model setting is incorrect.

The sponsor check verifies only that the name occurs in the retained text. It cannot tell an advertisement from a passing mention, so inspect the retained text before approving.

## Suggestion kinds

| Kind | What it proposes | What approving does |
|---|---|---|
| Trim | Removes leading or trailing text that is not the sponsor read, optionally correcting its sponsor | Replaces the text and intro and outro variants, plus the sponsor when included. The audio fingerprint is rebuilt from the trimmed text's span. If it cannot be rebuilt, the old fingerprint is disabled so it stops matching the removed text, and the failure is reported. The pattern continues to match by text, and Undo re-enables the fingerprint |
| Split | Two or more sponsors read back to back become separate patterns | Creates the new patterns and disables the original, with a reason noting the split. Each new pattern receives its own audio fingerprint from the original's source episode, if that episode's original audio is retained and the original's audio is enabled |
| Rename | The sponsor on the pattern does not match what is actually read, or a pattern with no sponsor names one in its text | Re-resolves the sponsor and updates the pattern's sponsor link. Undo clears it again |
| Category | The category does not match the pattern's content | Updates the pattern category |
| Retire | The pattern has not matched in a long time | Deactivates the pattern with a reason noting how long it went unused |
| Unnamed sponsor | The pattern's sponsor never appears in its text | Clears the sponsor link (`sponsor_id` becomes empty). The pattern remains active and continues to match |
| Flag | High false-positive rate, or content the model judges contaminated beyond a trim | Deactivates the pattern (or applies a trim, when the model's recommendation is a trim rather than disabling) |

Each card shows the suggestion's confidence and reasons.

A trim or sponsor rename may include a category correction in the same suggestion. Split pieces may include separate category corrections. A category-only suggestion appears when no other model change is proposed. Every category change still requires approval.

Patterns learned from SponsorBlock data (source `sponsorblock`) are reviewed like any other learned pattern and retain that source through every suggestion. A pattern learned without a sponsor is shown by its category name. For a sponsor or self-promotion pattern with no sponsor, the review asks the model for the name in the text, and the answer appears as a Rename suggestion. These patterns are never offered to AdSieve, including after cleanup; the model call goes to the provider you configured for cleanup.

The default prompt classifies the intended segment first. An intro, outro, or recap can receive a category correction while keeping its text; show-segment content is not contamination by itself.

## Sponsor names

Sponsor names learned from transcripts contain transcription errors, and a show or network can be stored as a sponsor. Each run also reviews sponsor rows with the same model, route, and run limits. The suggestions appear on the Cleanup tab above the pattern suggestions, and through `GET /patterns/cleanup/sponsor-suggestions`. They use the same approve, reject, and undo flow, one at a time (the bulk buttons apply to pattern suggestions). The Kind filter can show a single sponsor kind. Each card states the consequence before you approve:

- Rename: the old and new name.
- Merge: which sponsor is kept, which is retired, and how many patterns move.
- Not a sponsor: the name stops being used while its patterns remain.

| Kind | What it proposes | What approving does |
|---|---|---|
| `sponsor_rename` | The name is a misspelling or mishearing of a company | Gives the row the corrected name and retains the old name as an alias, so existing matches and the readiness name check still work |
| `sponsor_merge` | The row is the same company as another row | Moves the row's patterns and corrections to the other row and adds its name and aliases there as aliases. It also retires the row (`is_active` off, as a sponsor removed from the seed list is). A merge also stops the readiness check from rejecting a pattern for naming the other row. |
| `sponsor_not_sponsor` | The name is a show, host, or network, not an advertiser | Retires the row. Its patterns remain active and continue to match, since they were learned from real ad reads, and nothing is deleted. The name is no longer offered to the model, to sponsor lookup lists, or to the readiness name scan |

Which sponsors are reviewed: active sponsors created on this instance (not by community sync) that have at least one active learned pattern, never reviewed first, then oldest review. A sponsor is skipped until its name, aliases, or learned pattern set changes.

- Seed-list sponsors, sponsors created by community sync, and sponsors without learned patterns are not reviewed. A seed-list or synced sponsor is never renamed, merged away, or retired here because startup seeding and sync would restore the name. It can still be the row another sponsor is merged into.
- A run reviews at most the batch size set under Patterns per run, counting patterns and sponsors together. Sponsors use a fifth of it (at least one, none when the batch is 1), and the patterns take the rest. Sponsor reviews count in the run's reviewed and suggested totals.
- A sponsor whose review fails or comes back unusable three times is parked until a forced recheck, which also clears pending sponsor suggestions.

The model sees only the sponsor's name, its aliases, the nearest names on the built-in reference list, and up to three short samples of its pattern text. It answers keep, rename, merge, or not a sponsor. Every answer is checked against the database before it is stored, and again when you approve it:

- A rename must pass the shared sponsor name rule and differ from the current name. A name that another sponsor row already holds, active or retired, is rejected because that is a merge.
- A merge target must be an existing active sponsor other than the row itself, and the aliases must fit the limit of 10.
- Within one run, a sponsor is used by at most one proposal, so merges cannot chain or loop.
- Approving is rejected with a conflict when either row has changed since the review, or the name was taken in the meantime; the suggestion is then cleared.

Undo restores both rows and every pattern and correction that the approval moved. It is rejected when a later approval touched the same sponsor, or when a row, pattern, or correction it changed was edited afterward. Changes to sponsors take effect for running matchers and sponsor lists without a restart.

## Approve, reject, undo

Expand **Original pattern text** on a card to inspect the source of the
proposal. **Source context** appears when a retained transcript was available.
Trims show removed and retained text; combined edits also show the sponsor
change. **Load older suggestions** reaches older decisions, including approvals
you want to undo. Bulk actions apply to the selected loaded rows.

**Approve** applies the change in one transaction and saves the previous and
resulting states. It refuses to overwrite fields changed since review,
including manually edited intro and outro variants. **Reject** leaves the pattern
unchanged and acknowledges the reviewed version; rejecting an outdated
suggestion returns a conflict rather than marking newer text reviewed.
Model reviews are not repeated for unchanged text, sponsor, and category unless you force a recheck.

**Undo** restores the pattern from that snapshot. A trim or flag-trim restores the text and any sponsor or category fields included in the approval. A rename restores the sponsor and any category changed with it. A category suggestion restores the prior category. An unnamed-sponsor suggestion restores the cleared sponsor. Retire or a flag-disable restores active status. A split's undo re-enables the original pattern and disables the pieces that were created from it. Undo checks the fields it changed, so a later manual edit to one of those fields returns a conflict. If the source episode's original audio has expired, undoing a trim retains the trimmed fingerprint under the restored text, and the response reports `fingerprintStored` false.

Undo is rejected once a later suggestion has been approved against the same
pattern. Undo the later approval first. It also refuses to overwrite fields
edited after approval, including split children that were manually corrected.
Older approvals without enough saved state for a safe undo return a conflict.

## Force recheck

**Force recheck all** resets review eligibility for every active learned
pattern, including patterns with approved or rejected suggestions. It also
replaces all their pending suggestions, including those outside the first
batch. Approved, rejected, and undone decision records are retained. Disabled,
manual, and AdSieve patterns are excluded.

Click Force once, then use **Run now** or leave scheduling enabled to process
the remaining batches. Progress survives a server restart. Clicking Force
again starts another sweep from the beginning. The confirmation dialog warns
that pending suggestions will be replaced.

## Statistics

The Stats page's Pattern Cleanup section separates run totals, pattern checks, suggestions, action kinds, and request usage. `GET /api/v1/stats/cleanup` accepts the shared Stats filters: `from`, `to`, `podcastSlug`, `provider`, and `model`. Date ranges include whole days of the `tz` query parameter's time zone (default UTC).

Suggested and applied actions show Proposed, Accepted, Applied, and Reverted counts, as a table on wide screens and cards on mobile.

- Runs, checks, proposals, and linked usage use the cleanup run's start date.
- Unlinked Pattern Cleanup requests are grouped by request time and appear only when All Podcasts is selected. Their spend is not assigned to a feed.
- Legacy runs have unknown spend rather than an estimate. Historical per-pattern checks are unavailable.
- Where the original feed scope was not saved, a historical suggestion's scope is unknown, and it is not attributed to a selected feed.

How counts work:

- Checks count run/pattern pairs. Distinct checks count unique patterns in the selected run cohort.
- Suggestions and changed patterns count distinct pattern IDs.
- Action rows group by the action kind stored for each proposal. Proposed counts each run/pattern pair once per action type, regardless of status.
- Accepted includes actions later reverted. Applied means currently approved, so the two columns overlap. Reverted counts approved actions later undone.

Statuses:

- Pending actions await a decision, approved actions are applied, rejected actions were declined, and undone actions were approved and later reverted.
- Superseded counts pending actions replaced by a later proposal. Those records retain their rejected status and a superseded timestamp.
- Deleting a pattern preserves its action counts in a compact history record without its text or suggestion payload.

See [System One statistics](system-one.md#statistics) for logical calls, HTTP attempts, diagnostics, and usage accounting.

## API

All routes are under `/api/v1`, and every `POST` and `PUT` requires the `X-CSRF-Token` header once a password is set.

| Route | Purpose |
|---|---|
| `GET /patterns/cleanup` | Settings plus live state: `inProgress`, `lastRun` (start of the latest scheduled or manual run), `lastSummary` and `lastError` (latest finished run), pending counts by kind, and `sponsorPending` for sponsor-name suggestions |
| `PUT /settings/pattern-cleanup` | Update the seven settings |
| `POST /patterns/cleanup/run` | Start a run (`{"force": true}` to force, or `{"patternIds": [...]}`, 1 to 1000 IDs, to review exactly those patterns, in runs of 50 above that size). Returns 202 with `{"runId"}` (plus `batches` above 50 IDs), 400 `not_edited` for an unedited AdSieve pattern, and 409 if one is already running. The route is rate limited to 6 per hour |
| `GET /patterns/cleanup/runs` | Recent scheduled and manual runs, latest first; `?trigger=new_patterns` lists the new-patterns passes instead |
| `GET /patterns/cleanup/suggestions` | List suggestions, filterable by `status` and `kind`; paginate with `limit` (1 to 200, Default: 50) and `before_id` (smallest ID already loaded); `offset` remains supported |
| `POST /patterns/cleanup/suggestions/{id}/approve` | Approve one suggestion |
| `POST /patterns/cleanup/suggestions/{id}/reject` | Reject one suggestion |
| `POST /patterns/cleanup/suggestions/{id}/undo` | Undo an approved suggestion |
| `POST /patterns/cleanup/suggestions/bulk` | Approve or reject several IDs at once |
| `GET /patterns/cleanup/sponsor-suggestions` | List sponsor-name suggestions (`sponsor_rename`, `sponsor_merge`, `sponsor_not_sponsor`), filterable by `status` and `kind`, with the same paging |
| `POST /patterns/cleanup/sponsor-suggestions/{id}/approve` | Approve one sponsor-name suggestion; 409 `stale_suggestion` when the rows changed |
| `POST /patterns/cleanup/sponsor-suggestions/{id}/reject` | Reject one sponsor-name suggestion |
| `POST /patterns/cleanup/sponsor-suggestions/{id}/undo` | Undo an approved sponsor-name suggestion |

```bash
# Current status, settings, and pending counts
curl -s http://your-server:8000/api/v1/patterns/cleanup \
  -H "Cookie: $COOKIE"

# Start a run now
curl -s -X POST http://your-server:8000/api/v1/patterns/cleanup/run \
  -H "Cookie: $COOKIE" -H "X-CSRF-Token: $CSRF" \
  -H "Content-Type: application/json" -d '{"force": false}'

# List pending trims
curl -s "http://your-server:8000/api/v1/patterns/cleanup/suggestions?status=pending&kind=trim" \
  -H "Cookie: $COOKIE"

# Approve a suggestion
curl -s -X POST http://your-server:8000/api/v1/patterns/cleanup/suggestions/42/approve \
  -H "Cookie: $COOKIE" -H "X-CSRF-Token: $CSRF"
```

See [`openapi.yaml`](../openapi.yaml) for the full request and response schemas (`PatternCleanupStatus`, `PatternCleanupRun`, `PatternCleanupSuggestion`).

Run requests may omit the body. If supplied, the body must be a JSON object,
and `force` must be a boolean. Settings updates require a non-empty object;
`enabled` and `autoApplyNew` must be booleans, `cron` a string, and numeric settings integers.
Malformed requests return HTTP 400 before starting work or saving any fields.
Stale approvals, rejections, and unsafe undo operations return HTTP 409.

Suggestion pages are ordered by descending ID. Prefer `before_id` when decisions may change between pages: it avoids the skipped rows that offset pagination can produce when earlier suggestions leave the list. When supplied, `before_id` takes precedence over `offset`.

Suggestion payloads use camelCase. A flag recommending a trim uses `trimText`. Category corrections use `payload.category`, and a category-only suggestion uses kind `category`.
`before.textTemplate` is the original pattern text, and
optional `before.sourceContext` is the real retained transcript context.

## Settings reference

All settings are under `PUT /api/v1/settings/pattern-cleanup`. They are stored in the database only, with no environment variable backing.

| Payload key | Kind / range | Default |
|---|---|---|
| `enabled` | bool | `false` |
| `autoApplyNew` | bool; review new patterns in the background and apply a trim or split automatically; takes effect only while `enabled` is on | `false` |
| `cron` | 5-field cron expression, UTC | `0 4 * * 0` |
| `batchSize` | int, 1-200 | `25` |
| `unusedDays` | int, 7-3650 | `90` |
| `provider` | `primary`, `secondary`, or `same_as_detection`; `a`/`b` aliases accepted; blank or null inherits detection's slot | unset |
| `model` | string, up to 200 characters; blank or null inherits the detection model | unset |

The system prompt that the model receives is editable under Settings > Detection > Prompts ("Pattern Cleanup Prompt") like the other pipeline prompts, with its own reset-to-default control.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
