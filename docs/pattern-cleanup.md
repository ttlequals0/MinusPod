# Pattern Cleanup

[< Docs index](README.md) | [Project README](../README.md)

---

Off by default. A suggestion changes a pattern only after you approve it, except a split or text-only trim on a new pattern when [Fix new patterns automatically](#fix-new-patterns-automatically) is on.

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

Learned patterns: the list, one created from a confirmed detection, its detail and edit forms, merge suggestions, then Pattern Cleanup from Run now to approve and undo. Portrait cut and the file itself in [Videos](videos/README.md).

https://github.com/user-attachments/assets/d6091622-53ba-4856-985d-7b46c9a8e3f5

## What it does

A learned pattern is captured straight from a transcript. It often carries a few words of host banter or show content stitched onto the sponsor read, or merges two sponsors read back to back into one pattern. Pattern Cleanup runs an LLM over your learned pattern library and proposes trims, splits, sponsor renames, category corrections, or retirement for patterns that have stopped matching.

Review suggestions in the Cleanup tab on the Patterns page. An approved change keeps the pattern's prior state, so it can be undone later. Nothing in the pipeline reads a suggestion before you act on it.

## Scope: learned patterns only

Pattern Cleanup only reviews patterns where `created_by = 'auto'` and `source` is not `community` (local, imported or sponsorblock) and the pattern is active, meaning patterns MinusPod itself learned from your episodes. Scheduled and Run now runs never touch AdSieve patterns or manually created patterns. A run on a chosen set is the one exception, described next.

### Review a chosen set

The AdSieve review step can send a chosen set of patterns to cleanup first (Review with cleanup first). A run started with `patternIds` reviews exactly those patterns, up to 1000 in one request. It skips the statistics checks and the sponsor review. It also ignores the review stamp, so an unchanged pattern is reviewed again. It accepts your own patterns and AdSieve patterns you have edited. An unedited AdSieve pattern is refused with `not_edited`. You approve, reject and undo these suggestions the same way as any other, and approving one changes only your edited copy. See [AdSieve (Beta)](adsieve.md#submitting-your-own-patterns).

Up to 50 patterns run as one run. More are cleaned by one background worker in consecutive runs of 50, each a separate `manual` run in the history, and the request is one use of the 6 per hour limit. The worker waits up to 30 minutes between batches for a scheduled run or a new-patterns pass to release the lock, and stops with the reason `lock_timeout` after that. A batch that ends failed (three failed calls in a row, or a rate limit) stops the rest, and what was cleaned stays. `GET /patterns/cleanup` reports it in the `selection` block: state, batches and patterns done out of the total, the current run, the stop reason (`run_failed`, `lock_timeout`, `llm_disabled`, `interrupted` or `error`) and the error text, with credentials and URL secrets redacted. If the server restarts mid-selection the remaining batches are not resumed and the block reports it stopped with the reason `interrupted`. These are runs you start yourself, so like Run now they do not pause for episodes.

## Schedule and model choice

Settings > Detection > Pattern cleanup has:

- **Enable scheduled cleanup** - turns the cron schedule on or off. Run now works either way.
- **Schedule** - a 5-field cron expression, interpreted as UTC. Default `0 4 * * 0` (weekly, Sunday 04:00).
- **Cleanup Provider** / **Cleanup Model** - which credential slot and model review the patterns. Left blank, both inherit the detection stage's slot and model. A System One route is not supported: enabling cleanup or starting a run is blocked until you choose a chat provider and model. The UI recommends picking a higher-quality model here than you use for everyday detection. Cleanup runs far less often than detection, so the extra cost per call buys more reliable trims and splits.
- **Patterns per run** - how many patterns one run sends to the model, 1 to 200, default 25. Patterns never reviewed go first, then patterns whose reviews failed. Statistics checks cover all active learned patterns without model calls.
- **Retire after (days unused)** - how long without a match before cleanup suggests retiring a pattern, 7 to 3650 days, default 90.

Save configuration changes before starting a run. Run now and Force recheck
all use the saved provider, model, and batch size.

Turning the schedule on never starts a run right away. The next run waits for the first cron slot after that moment and the Last run time is unchanged. **Run now** always starts a run right away, subject to the usual lock (see below).

A run starts in a background thread and the API call returns once it is queued. The Settings card polls while a run is in progress and updates the last-run line (reviewed, suggested, skipped, and any error) once it finishes. Only one run can hold the lock at a time; starting another while one is active returns an in-progress error instead of queueing a second run.

Cleanup follows the selected provider's failover state between model calls.
Cancelling failover or recovering the original provider takes effect on the
next review. The failover provider uses its detection model for cleanup. A failed cleanup call is never retried on the failover provider and never switches ad detection to it.
Run-history `model`, `provider`, and `credentialSlot` describe the configured
route captured at the start. Individual request usage records show the
provider actually called, including failover retries.

## Fix new patterns automatically

Off by default. The **Fix new patterns automatically** switch in the Pattern cleanup settings (`autoApplyNew`) reviews each text pattern after the episode that learned it and applies a trim or split without waiting for you. It takes effect only while **Enable scheduled cleanup** is also on, and it uses the same provider, model and prompt. Turning either switch off keeps the saved value of the other and stops new patterns from being queued.

- **What is queued**: a text pattern newly inserted while an episode is processed, from detection or from a verification miss, while both switches are on. A pattern that reuses an existing near-duplicate, one made from a correction or by hand, and an AdSieve pattern are not queued. Episode processing only marks the new row; it never calls the model or waits. Nothing is queued while the LLM provider is `none` or the cleanup route is unsupported. Turning either switch off empties the queue within about a minute, and turning it back on does not requeue earlier patterns.
- **When the pass runs**: in the background, only while no episode is processing, oldest pattern first, at most **Patterns per run** patterns per pass. If an episode starts mid-pass, the pass stops after the pattern in hand and the rest stay queued. It needs a supported chat provider and model, and does nothing while the LLM provider is `none`.
- **Applied automatically**: a split, a trim that changes the text alone, and the naming of a sponsorless pattern when the proposed sponsor is already in your sponsor list. A trim counts at any size here, so removing a single word qualifies. A normal run still ignores a trim under 5 words and 10%.
- **Left for you to approve**: a trim that also corrects the sponsor or category, a split that changes a piece's category or names a piece's sponsor that the learning sponsor checks would reject (an unknown single short word, or a strict prefix of a registered sponsor), any other rename, a category change, retire and flag suggestions, a contaminated verdict, and any verdict on a pattern that has another pending suggestion, because approving one suggestion drops the others on that pattern. A trim or split also waits when its edges cannot be placed from word times (see Audio) or a piece would cross a merge or measured ad-insertion boundary recorded when the pattern was learned (a missing or unreadable record counts as unknown, so the suggestion waits).
- **Undo**: an automatic change goes through the same code as an approval, so it appears under Approved in the cleanup history, its stored result has `applied.auto` set to `true`, and Undo restores the pattern as usual. A suggestion you approve yourself has no `auto` key.
- **Audio**: each piece takes its start and end from the words it starts and ends on in the source episode's word-timed segments (a segment with no word times counts as one unit), not from an estimate inside a segment. A trim rebuilds the pattern's fingerprint over those words and fits the stored duration to them, and each split child gets a fingerprint and duration of its own, with no overlap between children. If the source episode's word-timed segments are gone, or an edge cannot be placed (it splits a word), the suggestion waits for you and nothing is guessed. With no retained original, or a rebuild that fails, the old fingerprint is turned off, so a fingerprint covering the removed text never matches. Undo restores it.
- **Matching**: a pattern waiting for its review (`cleanup_queued` in the patterns API) shows a "Waiting for review" badge on the Patterns page (cards, table and the pattern detail dialog), and its audio section says the pattern is waiting for review and disables adding audio from a source. It does not match by text or audio, is not promoted to a wider scope, is not offered for AdSieve sharing and does not count as a known sponsor. The ad is still found by normal detection, as before the pattern existed. The pattern still counts for the duplicate check, so several episodes in a backlog learn it once. It matches again as soon as it leaves the queue: kept, trimmed, split (the parent is turned off and the children are never queued), parked after three unusable answers, or the queue emptied because the feature was switched off. A failed model call keeps it queued, so an outage of the cleanup provider delays new patterns while detection is unaffected. A pattern waits at most 24 hours: after that it is released unreviewed, matches like any pattern learned with the feature off, and scheduled cleanup reviews it later. The queue is also emptied when the LLM provider is set to `none` or the cleanup route becomes unsupported.
- **Failures**: when the model call fails or the provider rate limits, the pass stops and the pattern stays queued; the next pass starts at least 10 minutes after the failed one began. An answer that cannot be used, or a failure after the model answered, counts as a failed review, as in any run. After three in a row the pattern leaves the queue and is parked until you force a recheck. A suggestion that can no longer be applied (the pattern changed, for example) is logged and left as it is.
- **Priority**: an episode never waits on the pass. The pass holds no lock or write transaction that episodes use while a model call or audio rebuild runs, and it sends one request per pattern with no retries and no switch to a standby provider. A failed or rate-limited call neither pauses the queue nor changes which provider the next episode uses. The requests still count toward any manual request cap. A model call already running when an episode starts ends within 60 seconds, and a timeout counts as a failed call. An audio rebuild already running is not interrupted. A trim or split that was ready to apply at that moment is applied on the next pass without another model call.
- **Running episodes**: an episode already being processed keeps the patterns it loaded; the next one uses the changed patterns.

These passes are recorded as runs with the trigger `new_patterns`. They stay out of the run list, `lastRun`, `lastSummary` and the weekly schedule; `GET /patterns/cleanup/runs?trigger=new_patterns` lists them.

## How suggestions are produced

Each run checks active learned patterns for three conditions without calling the model:

- **Retire**: the pattern has had no match in longer than the configured unused-days window (or never matched). It is also old enough that it is not a freshly learned pattern waiting for its first match.
- **Flag**: the pattern already has a high false-positive rate relative to its confirmations.
- **Unnamed sponsor**: the pattern has a sponsor, but neither its name nor an alias appears in its text, and no domain or promo code in the text backs the name.

A false-positive flag requires at least two false positives and at least as
many false positives as confirmations. These checks continue after the model
has reviewed unchanged text and sponsor, and still work when the model is unavailable.
Rejecting a statistical suggestion acknowledges that evidence: the same
inactivity period, false-positive count, or sponsor and text pairing is not proposed again. A new false
positive, a new match followed by another unused period, changed pattern text,
a changed retirement threshold, or a changed sponsor can produce a new suggestion. Improving
confirmation counts alone does not repeat a dismissed false-positive flag.

For patterns due for model review, it then asks the model to review the text.
When the episode the pattern was learned from still has its original
transcript retained, the prompt includes about 45 seconds of transcript on
each side of the pattern's location, with the pattern's own span marked.
This context is saved with the suggestion for human review. Without a
retained transcript, the model works from the pattern text by itself.

The model's answer goes through a validation gate before anything is stored:

- Any text it proposes keeping must be a close match to a real contiguous slice of the original pattern text (a near-substring; similar wording does not qualify).
- A trim must remove at least 5 words or 10% of the original. A smaller trim is ignored, but a valid sponsor correction can still become a rename suggestion.
- A split's pieces must not overlap, and each piece must mention its own sponsor.
- A trim must keep the recorded sponsor when the original text names it. If the sponsor is absent or unknown, it must retain a name from the sponsor list. A combined trim and sponsor correction can instead use the validated new sponsor in the retained text.
- A rename must name a sponsor that is both present in the text and a valid sponsor name. The podcast's own title or slug is never accepted as a sponsor.
- A trim can include a sponsor correction in the same proposal. The corrected sponsor must occur in the retained text; approval and undo apply both changes together.
- A category correction must use one of the existing segment categories. Split pieces may receive separate categories.
- Confidence must be a finite number from 0 to 1. Confidence below 0.5 is dropped.

A pattern is parked after three failed reviews in a row across runs, whether the gate rejected the answer or the call itself failed. Later runs skip it until you force a recheck. A failed pattern also moves to the back of the queue, so it cannot hold up the rest of the batch. Three failed review calls in a row within one run stop that run as failed, since that usually means the provider or model setting is wrong.

The sponsor check verifies that the name occurs in the retained text. It cannot distinguish an advertisement from a passing mention, so inspect the kept text before approving.

## Suggestion kinds

| Kind | What it proposes | What approving does |
|---|---|---|
| Trim | Removes leading and/or trailing text that isn't the sponsor read, optionally correcting its sponsor | Replaces the text and intro/outro variants, plus the sponsor when included. The audio fingerprint is rebuilt from the trimmed text's span. If it cannot be rebuilt, the old fingerprint is turned off so it stops matching the removed text, and the failure is reported. The pattern keeps matching by text, and Undo turns the fingerprint back on |
| Split | Two or more sponsors read back to back become separate patterns | Creates the new patterns and disables the original, with a reason noting the split. Each new pattern gets its own audio fingerprint from the original's source episode, if that episode's original audio is retained and the original's audio is on |
| Rename | The sponsor on the pattern doesn't match what's actually read, or a pattern with no sponsor names one in its text | Re-resolves the sponsor and updates the pattern's sponsor link. Undo clears it again |
| Category | The category doesn't match the pattern's content | Updates the pattern category |
| Retire | The pattern hasn't matched in a long time | Deactivates the pattern with a reason noting how long it went unused |
| Unnamed sponsor | The pattern's sponsor never appears in its own text | Clears the sponsor link (`sponsor_id` becomes empty). The pattern stays active and keeps matching |
| Flag | High false-positive rate, or content the model judges contaminated beyond a trim | Deactivates the pattern (or applies a trim, when the model's recommendation is a trim rather than disabling) |

Each card shows the suggestion's confidence and reasons. Statistics-only suggestions are generated without a model call.

A trim or sponsor rename can include a category correction in the same suggestion. Split pieces can carry separate category corrections. A category-only suggestion appears when no other model change is proposed. Every category change still requires approval.

Patterns learned from SponsorBlock data (source `sponsorblock`) are reviewed like any other learned pattern and keep that source through every suggestion. One learned without a sponsor is shown by its category name. For a sponsor or self-promotion pattern with no sponsor, the review asks the model for the name in the text, and the answer arrives as a Rename suggestion. These patterns are never offered to AdSieve, including after cleanup; the model call goes to the provider you configured for cleanup.

The default prompt classifies the intended segment first. An intro, outro, or recap can receive a category correction while keeping its text; show-segment content is not contamination by itself.

## Sponsor names

Sponsor names learned from transcripts carry transcription errors, and a show or network can be stored as a sponsor. Each run also reviews sponsor rows with the same model, route and run limits. These suggestions appear on the Cleanup tab of the Patterns page, above the pattern suggestions, and through `GET /patterns/cleanup/sponsor-suggestions`. They use the same approve, reject and undo flow. Each card states the consequence before you approve: a rename shows the old and new name, a merge shows which sponsor is kept, which is retired and how many patterns move, and not a sponsor says the name stops being used while its patterns stay. The Kind filter can show one sponsor kind. Sponsor suggestions are decided one at a time; the bulk buttons apply to pattern suggestions.

| Kind | What it proposes | What approving does |
|---|---|---|
| `sponsor_rename` | The name is a misspelling or mishearing of a company | Gives the row the corrected name and keeps the old name as an alias, so existing matches and the readiness name check still work |
| `sponsor_merge` | The row is the same company as another row | Moves the row's patterns and corrections to the other row, adds its name and aliases there as aliases, and retires the row (`is_active` off, as a sponsor removed from the seed list is). A merge also stops the readiness check from rejecting a pattern for naming the other row. |
| `sponsor_not_sponsor` | The name is a show, host or network, not an advertiser | Retires the row. Its patterns stay active and keep matching, since they were learned from real ad reads, and nothing is deleted. The name is no longer offered to the model, to sponsor lookup lists or to the readiness name scan |

Which sponsors are reviewed: active sponsors made on this instance (not by community sync) that have at least one active learned pattern, never reviewed first, then oldest review. A sponsor is skipped until its name, aliases or learned pattern set changes. Seed-list sponsors, sponsors created by community sync and sponsors without learned patterns are not reviewed, and a seed-list or synced sponsor is never renamed, merged away or retired here, because startup seeding and sync would put the name back. A seed-list or synced sponsor can still be the row another sponsor is merged into. A run reviews at most the batch size set under Patterns per run, counting patterns and sponsors together; sponsors use a fifth of it (at least one, none when the batch is 1) and the patterns take the rest. Sponsor reviews are counted in the run's reviewed and suggested totals. A sponsor whose review fails or comes back unusable three times is parked until a forced recheck, which also clears pending sponsor suggestions.

The model sees only the sponsor's name, its aliases, the nearest names on the built-in reference list and up to three short samples of its pattern text. It answers keep, rename, merge or not a sponsor. Every answer is checked against the database before it is stored, and again when you approve it:

- A rename must pass the shared sponsor name rule and differ from the current name. A name another sponsor row already holds, active or retired, is refused, because that is a merge.
- A merge target must be an existing active sponsor other than the row itself, and the aliases must fit the limit of 10.
- Within one run a sponsor is used by at most one proposal, so merges cannot chain or loop.
- Approving is refused with a conflict when either row changed since the review, or the name was taken meanwhile; the suggestion is then cleared.

Undo restores both rows and every pattern and correction the approval moved. It is refused when a later approval touched the same sponsor, or when a row, pattern or correction it changed was edited afterward. Changes to sponsors take effect for running matchers and sponsor lists without a restart.

## Approve, reject, undo

Expand **Original pattern text** on any card to inspect the source of the
proposal. **Source context** appears when a retained transcript was available.
Trims show removed and retained text; combined edits also show the sponsor
change. Use **Load older suggestions** to reach older decisions, including
approvals you want to undo. Bulk actions apply to the selected loaded rows.

**Approve** applies the change in one transaction and saves the previous and
resulting states. It refuses to overwrite fields changed since review,
including manually edited intro/outro variants. **Reject** leaves the pattern
untouched and acknowledges the reviewed version; rejecting an outdated
suggestion returns a conflict instead of marking newer text reviewed.
Model reviews are not repeated for unchanged text, sponsor, and category unless you force a recheck.

**Undo** restores the pattern from that snapshot. A trim or flag-trim restores the text and any sponsor or category fields included in the approval. A rename restores the sponsor and any category changed with it. A category suggestion restores the prior category. An unnamed-sponsor suggestion restores the cleared sponsor. Retire or a flag-disable restores active status. A split's undo re-enables the original pattern and disables the pieces that were created from it. Undo checks the fields it changed, so a later manual edit to one of those fields returns a conflict. If the source episode's original audio has expired, undoing a trim keeps the trimmed fingerprint under the restored text, and the response reports `fingerprintStored` false.

Undo is refused once a later suggestion has been approved against the same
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

Suggested and applied actions use a table on wider screens and stacked cards on mobile. Both show Proposed, Accepted, Applied, and Reverted counts.

Runs, checks, proposals, and linked usage use the cleanup run's start date. Unlinked Pattern Cleanup requests are grouped by request time and appear only when All Podcasts is selected; their spend is not assigned to a feed. Legacy runs have unknown spend rather than an estimated value. Historical per-pattern checks are unavailable. Where the original feed scope was not saved, a historical suggestion's scope is unknown and it is not attributed to a selected feed.

Checks count run/pattern pairs; distinct checks count unique patterns in the selected run cohort. Suggestions and changed patterns count distinct pattern IDs. Action rows group by the action kind stored for each proposal, not every field that an action changed. Proposed counts each run/pattern pair once per action type, regardless of suggestion status.

Accepted includes actions later reverted. Applied means currently approved, and the accepted and applied columns overlap. Reverted counts approved actions later undone.

Pending actions await a decision. Approved actions are applied. Rejected actions were declined, while undone actions were approved and later reverted. Superseded counts pending actions replaced by a later proposal; those records retain their rejected status and a superseded timestamp. Deleting a pattern preserves its action counts in a compact history record without retaining its text or suggestion payload.

See [System One statistics](system-one.md#statistics) for logical calls, HTTP attempts, diagnostics, and usage accounting.

## API

All routes are under `/api/v1`, and every `POST`/`PUT` needs the `X-CSRF-Token` header once a password is set.

| Route | Purpose |
|---|---|
| `GET /patterns/cleanup` | Settings plus live state: `inProgress`, `lastRun` (start of the newest scheduled or manual run), `lastSummary` and `lastError` (newest finished run), pending counts by kind, and `sponsorPending` for sponsor-name suggestions |
| `PUT /settings/pattern-cleanup` | Update the seven settings |
| `POST /patterns/cleanup/run` | Start a run (`{"force": true}` to force, or `{"patternIds": [...]}`, 1 to 1000 ids, to review exactly those patterns, in runs of 50 above that size); 202 with `{"runId"}` (plus `batches` above 50 ids), 400 `not_edited` for an unedited AdSieve pattern, 409 if one is already running, rate limited to 6/hour |
| `GET /patterns/cleanup/runs` | Recent scheduled and manual runs, newest first; `?trigger=new_patterns` lists the new-patterns passes instead |
| `GET /patterns/cleanup/suggestions` | List suggestions, filterable by `status` and `kind`; paginate with `limit` (1-200, default 50) and `before_id` (smallest id already loaded); `offset` remains supported |
| `POST /patterns/cleanup/suggestions/{id}/approve` | Approve one suggestion |
| `POST /patterns/cleanup/suggestions/{id}/reject` | Reject one suggestion |
| `POST /patterns/cleanup/suggestions/{id}/undo` | Undo an approved suggestion |
| `POST /patterns/cleanup/suggestions/bulk` | Approve or reject several ids at once |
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

Run requests may omit the body. If supplied, the body must be a JSON object
and `force` must be a boolean. Settings updates require a non-empty object;
`enabled` and `autoApplyNew` must be booleans, `cron` a string, and numeric settings integers.
Malformed requests return HTTP 400 before starting work or saving any fields.
Stale approvals, rejections, and unsafe undo operations return HTTP 409.

Suggestion pages are ordered by descending id. Prefer `before_id` when decisions may change between pages: it avoids the skipped rows that offset pagination can produce when earlier suggestions leave the list. When supplied, `before_id` takes precedence over `offset`.

Suggestion payloads use camelCase. A flag recommending a trim uses `trimText`. Category corrections use `payload.category`, and a category-only suggestion uses kind `category`.
`before.textTemplate` is the original pattern text, and
optional `before.sourceContext` is the real retained transcript context.

## Settings reference

All settings are under `PUT /api/v1/settings/pattern-cleanup`; database only, no environment variable backing.

| Payload key | Kind / range | Default |
|---|---|---|
| `enabled` | bool | `false` |
| `autoApplyNew` | bool; review new patterns in the background and apply a trim or split automatically; takes effect only while `enabled` is on | `false` |
| `cron` | 5-field cron expression, UTC | `0 4 * * 0` |
| `batchSize` | int, 1-200 | `25` |
| `unusedDays` | int, 7-3650 | `90` |
| `provider` | `primary`, `secondary`, or `same_as_detection`; `a`/`b` aliases accepted; blank or null inherits detection's slot | unset |
| `model` | string, up to 200 characters; blank or null inherits the detection model | unset |

The system prompt the model receives is editable under Settings > Detection > Prompts ("Pattern Cleanup Prompt") like the other pipeline prompts, with its own reset-to-default control.

---

[< Docs index](README.md) | [Project README](../README.md)
