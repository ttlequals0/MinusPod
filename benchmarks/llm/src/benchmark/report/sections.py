"""Markdown section builders for the benchmark report."""
from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict

from utils.time import utc_now_iso

from .. import metrics, pricing
from ..corpus import Episode
from .aggregate import (
    CALIBRATION_BIN_LABELS,
    CALIBRATION_BINS,
    ModelStats,
    _assign_tiers,
    _avg_f1,
    _ci_half_width,
    _error_message,
    _is_moderation_block,
    _per_model_alignment,
)


def _is_free_tier(s: ModelStats) -> bool:
    return s.total_episode_cost == 0 and not s.native_unknown_cost_requests


def _cost_label(s):
    if s.native_unknown_cost_requests:
        return 'unknown'
    value = s.total_episode_cost
    return f'${value:.8f}' if 0 < value < 0.0001 else f'${value:.4f}'


# HTTP 5xx detector for the failures classifier. Matches "500", "502", etc.
# but not arbitrary substrings like "5 minutes".
_SERVER_5XX_RE = re.compile(r"\b5\d{2}\b")


def _error_bucket(msg: str) -> str:
    m = msg.lower()
    if _is_moderation_block(m): return "Provider content moderation rejection"
    if "rate" in m and "limit" in m: return "Rate-limited"
    if "timeout" in m: return "Timeout"
    # Policy blocks arrive as 404, so they must precede the generic 404 rule or
    # a correct slug reads as a wrong one. Match the policy wording, not a bare
    # "no endpoints", which also covers models that have no provider at all.
    if "data policy" in m or "no allowed providers" in m:
        return "Account gating (provider policy)"
    if "404" in m: return "Unknown model (404)"
    if "temperature" in m and "deprecated" in m: return "Deprecated parameter (`temperature`)"
    if "401" in m or "unauthor" in m: return "Auth failure"
    if "requires more credits" in m or "error code: 402" in m: return "Credits exhausted"
    if "age confirmation" in m: return "Account gating (age confirmation)"
    if _SERVER_5XX_RE.search(m): return "Server-side 5xx"
    return "Other"


def _moderation_pct(s: ModelStats) -> float:
    """Share of attempted calls the provider refused on content grounds."""
    if not s.attempted_count:
        return 0.0
    return s.moderation_blocked / s.attempted_count


def _compliance_cell(s: ModelStats) -> str:
    return "n/a" if s.decision or s.json_compliance_mean is None else f"{s.json_compliance_mean:.2f}"


# Share of calls cut off at max_tokens from which a model carries the truncated flag.
TRUNCATION_FLAG_THRESHOLD = 0.05


def _reliability_flags(s: ModelStats) -> str:
    """Flags that caveat a ranking without reordering it."""
    flags: list[str] = []
    if not s.decision:
        truncated = s.truncated_count / s.call_count if s.call_count else 0.0
        if truncated >= TRUNCATION_FLAG_THRESHOLD:
            flags.append(f"(!) truncated {truncated:.0%}")
        if s.raised_cap_count:
            share = max(s.raised_cap_count / s.call_count, 0.01)
            flags.append(f"(!) max_tokens {s.max_cap_seen} on {share:.0%} of calls")
        if s.json_compliance_mean is not None and s.json_compliance_mean < 0.90:
            fence_only = s.fenced_count > 0 and s.json_compliance_unfenced_mean >= 0.90
            flags.append("(!) fenced JSON" if fence_only else "(!) brittle JSON")
    if s.no_ad_pass and not all(s.no_ad_pass.values()):
        flags.append("(!) fails no-ad control")
    # A blocked window never reaches scoring, so the score above it is computed
    # on a subset of the corpus. That is a stronger caveat than the others.
    mod = _moderation_pct(s)
    if mod > 0:
        flags.append(f"(!!) moderation blocked {mod:.1%}")
    return " ".join(flags)


def _render_tldr(stats: dict[str, ModelStats], episodes: list[Episode],
                 free_variants: frozenset[str] = frozenset()) -> str:
    cis = {s.model: _ci_half_width(list(s.f05_per_episode.values())) for s in stats.values()}

    accuracy_rows = sorted(stats.values(), key=lambda s: s.avg_f05, reverse=True)
    acc_tiers = _assign_tiers(accuracy_rows)
    paid_rows = [s for s in stats.values() if not _is_free_tier(s)]
    free_rows = [s for s in stats.values() if _is_free_tier(s)]
    value_rows = sorted((s for s in paid_rows
                         if s.total_episode_cost > 0 and not s.native_unknown_cost_requests),
                        key=lambda s: s.avg_f05 / s.total_episode_cost, reverse=True)
    # Free-variant rows keep their paid cost elsewhere but also rank in the free table.
    free_variant_rows = [s for s in paid_rows if s.model in free_variants]
    free_by_f05 = sorted(free_rows + free_variant_rows, key=lambda s: s.avg_f05, reverse=True)

    lines = ["## TL;DR", "", "### Best Accuracy (F0.5 @ IoU >= 0.5)", ""]
    lines.append(
        "Models ranked by F0.5 (precision weighted 2x recall) against human-verified ground truth. "
        "MinusPod cuts what it flags, so a false positive (cutting real content) costs more than a false "
        "negative (leaving an ad in), and F0.5 penalizes it more. A model shares the tier above it "
        "unless it scores consistently lower across the same episodes (paired one-sided t-test, 95%). "
        "Models that trade wins episode to episode share a tier, so order within a tier is not meaningful on this "
        f"{sum(1 for e in episodes if not e.truth.is_no_ad_episode)}-episode corpus. Flags caveat a model "
        "without changing its rank. `truncated N%` is the share of calls cut off at max_tokens, which score as "
        "no ads found. `fenced JSON` and `brittle JSON` both mean JSON compliance is under 0.90. "
        "Fenced means the only fault is a markdown code fence around valid JSON, which the parser reads. "
        "Brittle covers every other kind of recovery. "
        "`max_tokens N on P% of calls` means those calls were cut off and rerun with a higher output cap than "
        "the app's default. The row describes an install that raises the detection token limit."
        + (" Cost includes free-tier models (shown at $0.00)." if free_rows else "")
    )
    lines.append("")
    lines.append("| Tier | Model | F0.5 | 95% CI | Precision | Recall | F1 | Cost / episode | p50 latency | JSON compliance | Flags |")
    lines.append("|------|-------|------|--------|-----------|--------|----|----------------|-------------|-----------------|-------|")
    for tier, s in zip(acc_tiers, accuracy_rows):
        lines.append(
            f"| {tier} | `{s.model}` | {s.avg_f05:.3f} | +/-{cis[s.model]:.3f} | "
            f"{s.avg_precision:.3f} | {s.avg_recall:.3f} | {s.avg_f1:.3f} | "
            f"{_cost_label(s)} | {s.p50_call_latency_ms / 1000:.1f}s | "
            f"{_compliance_cell(s)} | {_reliability_flags(s)} |"
        )

    lines += ["", "### Best Value (F0.5 per dollar)", ""]
    free_note = ("; they are ranked under Best Free-Tier below" if free_rows
                 else " (none in this roster cost $0.00; rows with a free variant are also listed "
                      "under Best Free-Tier below)" if free_variant_rows
                 else " (none in this roster cost $0.00)")
    lines.append(
        "Paid-tier only, ranked by F0.5 per dollar. Free-tier models are excluded because F0.5 / 0 is "
        f"undefined{free_note}. This table has no confidence tiers, but the reliability flags still apply."
    )
    lines.append("")
    lines.append("| Rank | Model | F0.5/$ | F0.5 | F1 | Cost / episode | Flags |")
    lines.append("|------|-------|--------|------|----|----------------|-------|")
    for i, s in enumerate(value_rows, 1):
        lines.append(
            f"| {i} | `{s.model}` | {s.avg_f05 / s.total_episode_cost:.2f} | {s.avg_f05:.3f} | "
            f"{s.avg_f1:.3f} | {_cost_label(s)} | {_reliability_flags(s)} |"
        )

    if free_by_f05:
        free_tiers = _assign_tiers(free_by_f05)
        lines += ["", "### Best Free-Tier (F0.5)", ""]
        lines.append(
            "Models that cost $0.00, ranked by F0.5 with the same CI and flags as Best Accuracy. "
            "Tiers are computed within the free-tier set, so a tier letter here is not "
            "comparable to one in Best Accuracy. Free-tier eligibility on OpenRouter depends on the "
            "attribution headers the benchmark sends (`HTTP-Referer`, `X-Title`); without them a model "
            "shown as free may bill on your deployment."
            + (" Rows marked (free variant available) were measured on the paid route; the free route "
               "has daily request limits and was slower in testing." if free_variant_rows else "")
        )
        lines.append("")
        lines.append("| Tier | Model | F0.5 | 95% CI | Precision | Recall | F1 | p50 latency | JSON compliance | Flags |")
        lines.append("|------|-------|------|--------|-----------|--------|----|-------------|-----------------|-------|")
        for tier, s in zip(free_tiers, free_by_f05):
            lines.append(
                f"| {tier} | `{s.model}` | {s.avg_f05:.3f} | +/-{cis[s.model]:.3f} | "
                f"{s.avg_precision:.3f} | {s.avg_recall:.3f} | {s.avg_f1:.3f} | "
                f"{s.p50_call_latency_ms / 1000:.1f}s | {_compliance_cell(s)} | {_reliability_flags(s)} |"
            )

    return "\n".join(lines)


def _render_quick_comparison(stats: dict[str, ModelStats], episodes: list[Episode]) -> str:
    ad_eps = [ep for ep in episodes if not ep.truth.is_no_ad_episode]
    no_ad_eps = [ep for ep in episodes if ep.truth.is_no_ad_episode]
    header = ["Model", "F1", "Cost/ep", "p50"]
    header += [ep.ep_id for ep in ad_eps]
    header += [f"{ep.ep_id} (no-ad)" for ep in no_ad_eps]
    header += ["F1 stdev", "Moderation blocked"]

    lines = [
        "## Quick Comparison",
        "",
        "One row per model, one column per episode. The headline columns (`F1`, `Cost/ep`, `p50`) summarize all episodes. The per-episode columns show whether a model's average hides wide swings, such as a good overall score with a bad result on one genre. `F1 stdev` averages the per-trial standard deviations across episodes. High values mean the model isn't deterministic at temperature 0.0, so its single-trial F1 is noisy. `Moderation blocked` is the share of attempted calls the provider refused on content grounds. Those windows never reach scoring, so a non-zero value means that row's F1 covers a subset of the corpus and is not comparable to a row at `-`.",
        "",
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
    ]
    for s in sorted(stats.values(), key=lambda s: _avg_f1(s), reverse=True):
        cells = [f"`{s.model}`", f"{_avg_f1(s):.3f}", f"{_cost_label(s)}", f"{s.p50_call_latency_ms / 1000:.1f}s"]
        for ep in ad_eps:
            f1 = s.f1_per_episode.get(ep.ep_id)
            cells.append(f"{f1:.3f}" if f1 is not None else "-")
        for ep in no_ad_eps:
            if ep.ep_id in s.no_ad_pass:
                if s.no_ad_pass[ep.ep_id]:
                    cells.append("PASS")
                else:
                    cells.append(f"FAIL ({s.no_ad_fp_count.get(ep.ep_id, 0)} FP)")
            else:
                cells.append("-")
        stdevs = [s.f1_stdev_per_episode[k] for k in s.f1_stdev_per_episode]
        cells.append(f"{statistics.fmean(stdevs):.3f}" if stdevs else "-")
        mod = _moderation_pct(s)
        cells.append(f"{mod:.1%}" if mod > 0 else "-")
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _render_how_to_read(episodes: list[Episode]) -> str:
    no_ad = [e for e in episodes if e.truth.is_no_ad_episode]
    n_ad_bearing = len(episodes) - len(no_ad)
    no_ad_names = ", ".join(f"`{e.ep_id}`" for e in no_ad)
    no_ad_windows = sum(len(e.windows) for e in no_ad)
    return (
        "## Metric Key\n\n"
        "| Metric | Range | Direction | What it means |\n"
        "|--------|-------|-----------|---------------|\n"
        "| **F1 (accuracy)** | 0 to 1 | higher is better | Combined score of precision and recall against the human-verified ground-truth ad spans. F1 = 0 means the model found nothing right; F1 = 1 means it found every ad with the correct boundaries. Uses IoU >= 0.5 (predicted span must overlap truth span by at least half) to count a match, after both sides are canonicalized to per-break spans. |\n"
        "| **Cost / episode** | USD | lower is better | Average dollars per episode at the current pricing snapshot. Recomputed from token counts so all rows compare at the same prices regardless of when the call ran. |\n"
        "| **F1 / $** | ratio | higher is better | F1 divided by cost-per-episode. Cheap accurate models score highest. Free-tier models (when the roster has any) are rank-listed separately because the ratio is undefined. |\n"
        "| **p50 / p95 latency** | seconds | lower is better, with caveats | Median (p50) and tail (p95) wall-clock response time. **Note**: for models routed through OpenRouter (everything except `claude-*`), this includes OpenRouter's queueing and upstream-provider latency, not just the model itself. Treat as a load/availability indicator, not a model-quality signal. |\n"
        "| **JSON compliance** | 0 to 1 | higher is better | How cleanly responses parsed, averaged over calls. 1.0 = always the requested shape; lower = an unrequested object wrapper, markdown fences, extra fields like `sponsor`, or a regex fallback to extract. A response cut off at max_tokens is left out of this score and counted under the truncated flag. Calls made in json_object mode ask for `{\"ads\": [...]}`, so that wrapper scores 1.0 there and counts as a deviation only on older calls that asked for a bare array. Rows marked (decision) are decision models: they answer yes or no per transcript line and return no JSON, so JSON compliance does not apply to them. |\n"
        f"| **No-ad episode** | PASS / FAIL | PASS desired | Negative-control test on the {len(no_ad)} episode(s) verified to contain no ads ({no_ad_names}). PASS = zero predictions across all {no_ad_windows} of their windows. FAIL = the model false-positived on a non-ad segment, with the FP count shown. |\n"
        f"| **F1 stdev** | 0 to 1 | lower means more consistent | Standard deviation of F1 across the {n_ad_bearing} ad-bearing episodes. High stdev = inconsistent across content types. |\n"
        "| **Moderation blocked** | 0 to 100% | 0 desired | Share of attempted calls the provider refused on content grounds. Refused windows never reach scoring, so any non-zero value means that model's F1 was computed on a subset of the corpus and is not comparable to an unblocked row. |\n"
        "| **JSON mode** | `native` / `prompt-inject` / `mixed` | -- | How the model received its JSON-output instruction. `native` = provider accepted `response_format=json_object` for at least 95% of calls; `prompt-inject` = provider rejected it and the runner fell back to instructing JSON in the prompt for at least 95% of calls; `mixed` = neither path crossed the threshold (sample mostly comes from intermittent provider rejections). Reads from `json_format_used` in `calls.jsonl`. Useful when picking a model whose provider may not support native JSON mode -- a strong `JSON compliance` score from a `prompt-inject` model carries different weight than the same score from a `native` model. |\n\n"
        "### Glossary\n\n"
        "- **IoU (intersection over union)**: how much two time ranges overlap, `(overlap) / (union)`. 0 is no overlap, 1 is identical ranges. IoU >= 0.5 is the threshold for a predicted ad to match a truth ad.\n- **Per-break canonicalization**: before matching, predicted and truth spans less than 15 seconds apart are merged, so one span is one contiguous ad break. This mirrors the detection prompt's merge rule, so a model that reports one break as several adjacent spots isn't penalized.\n"
        "- **Trial**: each (model, episode) pair runs 5 trials at temperature 0.0 to surface non-determinism. Tables show F1 averaged across trials.\n"
        "- **Window**: each episode is split into 10-minute sliding windows that overlap by 3 minutes, and the model judges each window independently. Window predictions are stitched together for episode-level scoring.\n"
        "- **Schema violations**: number of responses with a missing required field, wrong type, or extra key. This doesn't tank F1 but signals brittleness.\n"
        "- **Extraction method**: the route the parser took to recover the ad list. `json_array_direct` is the cleanest; `regex_*` methods mean the JSON itself was malformed and the parser fell back to text matching.\n"
    )


def _render_failures(calls: list[dict]) -> str:
    """Surface every error row, classified, since failures often reveal production gotchas
    (content moderation, deprecated params, rate limits) the aggregate tables hide.

    `calls` is deduped (one row per work unit, last write wins).
    """
    errors = [r for r in calls if r.get("error")]
    if not errors:
        head = [
            "## Failures and provider issues",
            "",
            "No unresolved call errors. Every (model, episode, trial, window) tuple ended with a parseable response.",
        ]
        return "\n".join(head) + "\n"

    by_bucket: dict[str, list[dict]] = defaultdict(list)
    by_model: dict[str, int] = defaultdict(int)
    calls_by_model: dict[str, int] = defaultdict(int)
    for r in calls:
        calls_by_model[r["model"]] += 1
    for r in errors:
        msg = _error_message(r.get("error"))
        by_bucket[_error_bucket(msg)].append({**r, "_msg": msg})
        by_model[r["model"]] += 1

    lines = [
        "## Failures and provider issues",
        "",
        f"**{len(errors)} call(s) failed out of {len(calls)} total ({len(errors) * 100.0 / len(calls):.2f}%).** "
        "Failures are excluded from F1 / cost calculations, but they often surface production gotchas.",
        "",
        "### By category",
        "",
        "Errors grouped into coarse buckets. A model listed here is not necessarily broken: some categories are provider-side (content moderation, rate limits) and say more about routing reliability than model quality.",
        "",
        "| Category | Calls | Affected models |",
        "|----------|------:|-----------------|",
    ]
    for cat, recs in sorted(by_bucket.items(), key=lambda x: -len(x[1])):
        affected = sorted({r["model"] for r in recs})
        lines.append(f"| {cat} | {len(recs)} | {', '.join(f'`{m}`' for m in affected)} |")

    lines += [
        "",
        "### Per-model error count",
        "",
        "Errors grouped by model, with the failure rate as a share of that model's total calls. Rates under 1% are usually one-off provider hiccups. Rates above 5% suggest the model isn't viable in production with the current prompts and concurrency caps.",
        "",
        "| Model | Errors | of total |",
        "|---|---:|---:|",
    ]
    for m in sorted(by_model, key=lambda k: -by_model[k]):
        total = calls_by_model[m]
        lines.append(f"| `{m}` | {by_model[m]} | {by_model[m]}/{total} ({by_model[m] * 100.0 / total:.1f}%) |")

    lines += [
        "",
        "### Sample messages (first 3 per category)",
        "",
        "First three raw error messages per category, truncated to ~240 characters. Full text is in `results/raw/calls.jsonl`.",
        "",
    ]
    for cat, recs in sorted(by_bucket.items(), key=lambda x: -len(x[1])):
        lines.append(f"**{cat}** ({len(recs)})")
        for r in recs[:3]:
            preview = r["_msg"].replace("\n", " ")
            preview = preview[:240] + ("..." if len(preview) > 240 else "")
            lines.append(f"- `{r['model']}` on `{r['episode_id']}` (trial {r.get('trial')}, window {r.get('window_index')}): {preview}")
        if len(recs) > 3:
            lines.append(f"- ... and {len(recs) - 3} more")
        lines.append("")

    lines += [
        "### Why this section exists",
        "",
        "An aggregate compliance score doesn't show when a provider simply refuses to answer. Cases that have shown up here:",
        "",
        "- **Content moderation rejections** (Alibaba on Qwen, Google on Gemma, sometimes others): the provider's classifier blocks the prompt before the model runs. On real podcast transcripts this can happen on episodes with adult content, profanity, or politically sensitive topics. The rate is small but non-zero.",
        "- **Deprecated parameters**: the Claude 4.x family rejects `temperature`. The benchmark memoizes this per process and retries without it. The error shows which models take no legacy sampling controls.",
        "- **Rate limits**: tail latency or 429s under load. Not a model-quality issue, but it decides whether a provider can handle your throughput.",
        "",
    ]
    return "\n".join(lines)


def _chat_only_chart(stats: dict[str, ModelStats], alt: str, name: str, *, parsed_only: bool = False) -> str:
    # The chart leaves decision rows out and writes no file when nothing is left to plot.
    chat = [s for s in stats.values() if not s.decision]
    if not chat:
        return "Not applicable: every model in this roster is a decision model."
    if parsed_only and not any(s.extraction_method_counts for s in chat):
        return "Not applicable: no response was parsed."
    return f"![{alt}](report_assets/{name})"


def _render_charts_section(stats: dict[str, ModelStats]) -> str:
    pareto_sources = "Source data: [Best Accuracy](#best-accuracy-f05--iou--05), [Best Value](#best-value-f05-per-dollar)"
    if any(_is_free_tier(s) for s in stats.values()):
        pareto_sources += ", [Best Free-Tier](#best-free-tier-f05)"
    return (
        "## Charts\n\n"
        "### Cost vs F1 (Pareto)\n\n"
        "Each model is one colored point. Upper-left is the sweet spot (accurate, cheap) and lower-left is unhelpful (expensive, inaccurate). The legend lists each model's color with its F1 and cost per episode.\n\n"
        "![Cost vs F1 by model](report_assets/pareto.svg)\n\n"
        f"{pareto_sources}\n\n"
        "### Accuracy vs latency\n\n"
        "F0.5 (y) against p50 latency (x, log scale). Where the Pareto chart shows dollars, this one shows wall-clock time. Upper-left is accurate and fast. MinusPod's pipeline is offline, so a slow accurate model is usable, but the chart shows which models force a tradeoff. The OpenRouter latency caveat from the Metric Key applies.\n\n"
        "![Accuracy vs latency by model](report_assets/accuracy_latency.svg)\n\n"
        "Source data: [Best Accuracy](#best-accuracy-f05--iou--05) (F0.5), [Latency tail](#latency-tail) (p50)\n\n"
        "### JSON schema compliance\n\n"
        "How cleanly each model's responses parsed. Below 1.0, the parser had to recover from markdown fences, unrequested object wrappers, or extra fields.\n\n"
        f"{_chat_only_chart(stats, 'JSON compliance per model', 'compliance.svg')}\n\n"
        "Source data: [Per-Model Detail](#per-model-detail) (`JSON compliance` field)\n\n"
        "### F1 by episode (heatmap)\n\n"
        "F1 score for each (model, episode) pair. Greener is more accurate. The no-ad episodes are excluded because they are PASS/FAIL negative controls with no F1.\n\n"
        "![F1 score per model and episode](report_assets/episodes.svg)\n\n"
        "Source data: [Quick Comparison](#quick-comparison), [Per-Episode Detail](#per-episode-detail)\n\n"
        "### Confidence calibration (heatmap)\n\n"
        "One row per model, one column per self-reported confidence bin. Cell text is the actual hit rate at that bin plus the sample size; cell color is the calibration error (actual minus bin midpoint). Red cells mean the model claimed high confidence but was usually wrong; green is well-calibrated; blue is underconfident. Empty cells mean no predictions in that bin. Models are sorted from most overconfident (top) to most underconfident (bottom).\n\n"
        "![Confidence calibration per model](report_assets/calibration.svg)\n\n"
        "Source data: [Confidence calibration](#confidence-calibration) table\n\n"
        "### Latency percentiles\n\n"
        "p50, p90, p99, and max per model on a log scale. The gap between p99 and max shows how heavy the tail is. For OpenRouter-routed models, the tail also includes upstream provider load.\n\n"
        "![Latency percentiles per model](report_assets/latency_tail.svg)\n\n"
        "Source data: [Latency tail](#latency-tail) table\n\n"
        "### Cross-model agreement (window distribution)\n\n"
        "Histogram of how many models flagged at least one ad per (episode, window). The left side is windows nobody flagged (clear non-ad content), the right side is windows everyone flagged (clear sponsor reads). Bars in the middle are contested (some models said yes, some said no) and are candidates for ensemble voting or manual review. The bars don't show which models contributed; the next chart breaks it down per model.\n\n"
        "![Cross-model agreement histogram](report_assets/agreement.svg)\n\n"
        "Source data: [Cross-model agreement](#cross-model-agreement) table\n\n"
        "### Per-model alignment with majority\n\n"
        "Stacked horizontal bar per model. Green and blue segments are windows where the model voted with the majority (true positives and true negatives). Orange is windows where it voted yes and most others voted no (likely false positive or hallucination). Red is windows where it voted no and most others voted yes (likely missed real ad). The right-edge label is the alignment rate. Low alignment is insight or noise, depending on whether the calls that broke from consensus were right.\n\n"
        "![Per-model alignment with majority](report_assets/alignment.svg)\n\n"
        "Source data: [Per-model alignment with consensus](#per-model-alignment-with-consensus) table\n\n"
        "### Precision vs Recall (with F1 isocurves)\n\n"
        "Scatter of precision (y) vs recall (x) for each model. Dashed gray lines are F1 isocurves; points on the same dashed line have the same F1. Top-right is ideal (high precision and high recall), top-left is cautious (high precision, low recall), and bottom-right is greedy (high recall, low precision). Pick a precision-leaning model where false positives are expensive and a recall-leaning one where completeness comes first.\n\n"
        "![Precision vs recall scatter](report_assets/precision_recall.svg)\n\n"
        "Source data: [Precision, recall, and FP/FN breakdown](#precision-recall-and-fpfn-breakdown) table\n\n"
        "### Boundary accuracy (start + end MAE)\n\n"
        "Stacked horizontal bars per model: blue is mean absolute error on the predicted ad start in seconds, orange is the same for end. Total error is labeled at the right, sorted ascending so the cleanest boundaries are on top. Skewed bars (start much larger than end, or the reverse) mean the model systematically overshoots on one side. This matters if you cut audio downstream.\n\n"
        "![Boundary MAE per model](report_assets/boundary.svg)\n\n"
        "Source data: [Boundary accuracy](#boundary-accuracy) table\n\n"
        "### Token efficiency vs F1\n\n"
        "Scatter of output tokens per detected ad (x, log scale) vs F1 (y). Upper-left is the efficient zone: high accuracy with few output tokens. Right-side points are reasoning-heavy models that emit chain-of-thought alongside their JSON. A model far right at modest F1 pays for reasoning that didn't help.\n\n"
        "![Token efficiency vs F1](report_assets/token_efficiency.svg)\n\n"
        "Source data: [Output token efficiency](#output-token-efficiency) table\n\n"
        "### Cost split (input vs output)\n\n"
        "Stacked horizontal bars per model: blue is the input share of per-episode cost and orange is the output share. Totals are labeled at the right, sorted ascending. Every model reads the same transcripts, so a long blue bar is an expensive input price and a long orange bar is a talkative model. Reasoning models are mostly orange.\n\n"
        "![Cost split per model](report_assets/cost_split.svg)\n\n"
        "Source data: [Cost breakdown (input vs output)](#cost-breakdown-input-vs-output) table\n\n"
        "### Trial variance (determinism check)\n\n"
        "Horizontal bars of mean F1 stdev across episodes per model. All trials run at temperature 0.0 so well-behaved models cluster near zero. Bars are green below 0.02 (effectively deterministic), yellow from 0.02 to 0.05 (slight noise), and red above 0.05 (single-trial F1 numbers for the model are suspect). Dotted lines mark the 0.02 and 0.05 thresholds.\n\n"
        "![Trial F1 variance per model](report_assets/trial_variance.svg)\n\n"
        "Source data: [Trial variance (determinism check)](#trial-variance-determinism-check) table\n\n"
        "### Detection rate by ad length\n\n"
        "Heatmap of model (row) vs ad-length bucket (column); each cell is the detection rate with sample size. Greener caught more ads in that bucket, redder missed more. Models are sorted by overall detection rate, strongest on top. Empty (gray) cells mean the bucket had no truth ads for that model's trials.\n\n"
        "![Detection rate by ad length](report_assets/detection_by_length.svg)\n\n"
        "Source data: [Detection rate by ad characteristic > By ad length](#by-ad-length) table\n\n"
        "### Detection rate by ad position\n\n"
        "Same layout as the ad-length heatmap, with columns for episode position (pre-roll, mid-roll, post-roll). Pre-roll is easy because of clear show-intro transitions. Post-roll is harder because models near the end of long episodes often produce shorter responses or run out of context to anchor on.\n\n"
        "![Detection rate by ad position](report_assets/detection_by_position.svg)\n\n"
        "Source data: [Detection rate by ad characteristic > By ad position](#by-ad-position) table\n\n"
        "### Parser stress (extraction-method usage)\n\n"
        "Heatmap of model (row) vs extraction method (column); each cell is the number of responses parsed that way. Columns are ordered by total usage. `json_array_direct` is the clean path; everything else is a recovery path taken because the model added markdown fences, wrapped the array in an object, or returned malformed JSON. Models near the top use the clean path most often and are easier to consume operationally.\n\n"
        f"{_chat_only_chart(stats, 'Parser stress heatmap', 'parser_stress.svg', parsed_only=True)}\n\n"
        "Source data: [Parser stress test](#parser-stress-test) table\n"
    )


def _render_per_model_detail(stats: dict[str, ModelStats]) -> str:
    lines = [
        "### Per-Model Detail",
        "",
        "Full per-model profile: F1 averaged across episodes, total cost per episode at current pricing, p50 / p95 latency, JSON compliance, parse-failure rate, extraction-method distribution, and verbosity / truncation telemetry. `json_array_direct` and, on json_object calls, `json_object_ads_key` are the clean extraction methods; the rest are recovery paths. The verbosity row flags models that emit long `reason` fields or run out of token budget mid-response. Ordered by F1 descending.",
        "",
    ]
    for s in sorted(stats.values(), key=lambda s: _avg_f1(s), reverse=True):
        lines.append(f"#### `{s.model}`\n")
        lines.append(f"- F1 (avg across episodes): **{_avg_f1(s):.3f}**")
        lines.append(f"- Total cost / episode: **{_cost_label(s)}**")
        if s.native_known_cost_usd is not None:
            lines.append(f'- Known native request cost: USD {s.native_known_cost_usd}; '
                         f'{s.native_unknown_cost_requests} requests with unknown cost')
            lines.append(f'- Native usage: {s.native_request_count} requests; '
                         f'{s.native_unknown_usage_requests} requests with unknown tokens')
        lines.append(f"- p50 / p95 latency: {s.p50_call_latency_ms / 1000:.2f}s / {s.p95_call_latency_ms / 1000:.2f}s")
        lines.append(f"- JSON compliance: {_compliance_cell(s)}")
        lines.append(
            f"- JSON mode: {s.json_format_primary} "
            f"({s.json_format_native_pct:.0%} native, "
            f"{s.json_format_total} calls)"
        )
        lines.append(f"- Parse failure rate: {s.parse_failure_rate * 100:.1f}%")
        if s.id_contract_misses:
            lines.append(f"- ID-contract misses (fell back to timestamp parse): {s.id_contract_misses}")
        if s.extraction_method_counts:
            counts = ", ".join(f"`{k}`: {v}" for k, v in sorted(s.extraction_method_counts.items()))
            lines.append(f"- Extraction methods: {counts}")
        if s.call_count:
            verbose_pct = 100.0 * s.over_1024_count / s.call_count
            truncated_pct = 100.0 * s.truncated_count / s.call_count
            salvaged_pct = 100.0 * s.salvaged_count / s.call_count
            lines.append(
                f"- Verbosity: {s.over_1024_count}/{s.call_count} calls over 1024 output tokens ({verbose_pct:.1f}%); "
                f"{s.truncated_count} hit max_tokens ({truncated_pct:.1f}%); "
                f"{s.salvaged_count} salvaged from truncated JSON ({salvaged_pct:.1f}%)"
            )
        if s.schema_violations_total:
            lines.append(f"- Schema violations: {s.schema_violations_total}")
        categorized = s.category_present_total + s.category_missing_total
        if categorized:
            pct = 100.0 * s.category_present_total / categorized
            lines.append(
                f"- Segment category named on {s.category_present_total}/{categorized} "
                f"detections ({pct:.0f}%); the rest stay uncategorized "
                f"(resolver: {metrics.CATEGORY_RESOLVER})"
            )
        if s.extra_key_names:
            lines.append(f"- Extra keys observed: {', '.join(sorted(s.extra_key_names))}")
        lines.append("")
    return "\n".join(lines)


def _render_per_episode_detail(stats: dict[str, ModelStats], episodes: list[Episode]) -> str:
    lines = [
        "### Per-Episode Detail",
        "",
        "One subsection per episode, showing how every model performed on it. Ad-bearing episodes show F1 and the stdev across trials (high stdev means the number is noisy). The no-ad episode shows PASS / FAIL on the negative control: PASS is zero false positives across all windows, FAIL is a flagged non-ad, with the count.",
        "",
    ]
    for ep in episodes:
        lines.append(f"#### `{ep.ep_id}`: {ep.metadata.title}\n")
        lines.append(f"- Podcast: {ep.metadata.podcast_name}")
        lines.append(f"- Duration: {ep.metadata.duration / 60:.1f} min")
        if ep.truth.is_no_ad_episode:
            lines.append("- Truth: no-ads episode")
        else:
            lines.append(f"- Truth ads: {len(ep.truth.ads)}")
        lines.append("")
        if ep.truth.is_no_ad_episode:
            lines.append("| Model | Result | FP count |")
            lines.append("|-------|--------|----------|")
            for s in sorted(stats.values(), key=lambda s: s.no_ad_fp_count.get(ep.ep_id, 0)):
                if ep.ep_id in s.no_ad_pass:
                    result = "PASS" if s.no_ad_pass[ep.ep_id] else "FAIL"
                    lines.append(f"| `{s.model}` | {result} | {s.no_ad_fp_count.get(ep.ep_id, 0)} |")
        else:
            lines.append("| Model | F1 | F1 stdev |")
            lines.append("|-------|----|----------|")
            for s in sorted(stats.values(), key=lambda s: s.f1_per_episode.get(ep.ep_id, 0.0), reverse=True):
                f1 = s.f1_per_episode.get(ep.ep_id)
                if f1 is None:
                    continue
                stdev = s.f1_stdev_per_episode.get(ep.ep_id, 0.0)
                lines.append(f"| `{s.model}` | {f1:.3f} | {stdev:.3f} |")
        lines.append("")
    return "\n".join(lines)


def _render_parser_stress(stats: dict[str, ModelStats]) -> str:
    lines = [
        "### Parser stress test",
        "",
        "How each model's responses were parsed. Columns are extraction methods in alphabetical order; rows are models sorted by parse-failure rate, cleanest on top. `json_array_direct` is the happy path: a bare JSON array that `json.loads` handles directly. `markdown_code_block` means the triple-backtick fences were stripped first. `json_object_*` means the model wrapped the array in an outer object and the parser had to find the array key. `regex_*` are last-resort recovery paths. A model that needs anything but `json_array_direct` for most calls is fragile: it works today, but a small prompt change can break the parser.",
        "",
    ]
    stats = {k: s for k, s in stats.items() if not s.decision}
    methods = sorted({m for s in stats.values() for m in s.extraction_method_counts})
    if not methods:
        return "\n".join(lines + ["No data."])
    header = ["Model"] + methods
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + "|".join("---" for _ in header) + "|")
    for s in sorted(stats.values(), key=lambda s: s.parse_failure_rate):
        cells = [f"`{s.model}`"] + [str(s.extraction_method_counts.get(m, 0)) for m in methods]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _render_routed_models(calls: list[dict], routers: set[str]) -> str:
    """Calls per served model for the relabelled router rows present in the data."""
    present = {r["model"] for r in calls} & routers
    if not present:
        return ""
    lines = [
        "### Routed Models",
        "",
        "Rows marked (router) are routers, not single models. Each call went to whichever backing model the router picked, so a row measures the pool as a whole: what a user of that id gets on a random draw. Its numbers will not reproduce exactly on a rerun.",
    ]
    served: dict[str, Counter] = defaultdict(Counter)
    for r in calls:
        if r["model"] in present and r.get("served_model"):
            served[r["model"]][r["served_model"]] += 1
    if served:
        lines.append("")
    for model in sorted(served):
        counts = ", ".join(f"`{k}`: {v}" for k, v in sorted(served[model].items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(f"- `{model}`: {counts}")
    return "\n".join(lines)


def _render_deprecated(stats: dict[str, ModelStats]) -> str:
    lines = ["### Deprecated Models", ""]
    lines.append("Historical data preserved; excluded from headline rankings.")
    lines.append("")
    for s in stats.values():
        flags = _reliability_flags(s)
        lines.append(f"- `{s.model}`: F1 {_avg_f1(s):.3f}, cost {_cost_label(s)}/ep" + (f" {flags}" if flags else ""))
    return "\n".join(lines)


def _render_methodology(cfg, episodes, *, pricing_snapshot: pricing.PricingSnapshot) -> str:
    lines = [
        "## Methodology",
        "",
        "Settings for reproducing this run. The benchmark sends the same prompts MinusPod sends in production (same system prompt, sponsor list, and windowing), so the F1 numbers apply to production accuracy decisions. Cost is recomputed at report time from token counts against the active pricing snapshot, so all rows compare at the same prices.",
        "",
        f"- Trials per (model, episode): **{cfg.run.trials}**, temperature {cfg.run.temperature}",
        "- max_tokens: 4096 (matches MinusPod production). Rows flagged `max_tokens N` had their cut-off calls rerun at N",
        f"- response_format: {cfg.run.response_format} (with prompt-injection fallback when provider rejects native). In json_object mode chat models also get production's list instruction, which asks for the array under an `ads` key",
        "- Window size: 10 min, overlap: 3 min (imported from MinusPod's create_windows)",
        f"- Pricing snapshot: {pricing_snapshot.captured_at}",
        f"- Corpus episodes: {len(episodes)}",
    ]
    return "\n".join(lines)


# Whisper configuration of the production instance that supplied data/corpus/
# transcripts. Hardcoded (production defaults, not benchmark config); update and
# regenerate the report if the source instance changes.
_WHISPER_CONFIG_TABLE = [
    ("Model", "`large-v3`"),
    ("Backend", "local (faster-whisper, CUDA GPU)"),
    ("Compute type", "`auto` (resolves to `float16` on CUDA)"),
    ("Language", "`en` (forced English, not auto-detect)"),
    ("VAD gap detection", "on (start 3.0s / mid 8.0s / tail 3.0s)"),
]


_WHISPER_TRANSCRIBE_SNIPPET = """\
WhisperModel(model_size=\"large-v3\", device=\"cuda\", compute_type=\"auto\")
model.transcribe(
    audio,
    language=\"en\",
    initial_prompt=<podcast name + SEED_SPONSORS vocabulary>,
    beam_size=5,
    batch_size=<adaptive: 16/12/8/4 by episode length>,
    word_timestamps=True,
    vad_filter=True,
    vad_parameters={\"min_silence_duration_ms\": 1000, \"speech_pad_ms\": 600, \"threshold\": 0.3},
)"""


def _seed_sponsors() -> list[dict] | None:
    """Pull SEED_SPONSORS ({name, aliases, category} dicts) from MinusPod at render time.

    Returns entries sorted case-insensitively by name, or None if the import path is
    unavailable (e.g. outside a MinusPod checkout)."""
    try:
        from utils.constants import SEED_SPONSORS  # type: ignore[import-not-found]
    except ImportError:
        return None
    entries = [s for s in SEED_SPONSORS if isinstance(s, dict) and s.get("name")]
    return sorted(entries, key=lambda s: s["name"].lower())


def _sponsor_aliases() -> dict | None:
    """Pull SPONSOR_ALIASES from MinusPod at render time.

    This is the post-transcription mishearing-correction map (`a firm` -> `Affirm`), distinct from
    each SEED_SPONSORS entry's aliases. Returns None if the import fails."""
    try:
        from utils.constants import SPONSOR_ALIASES  # type: ignore[import-not-found]
    except ImportError:
        return None
    return dict(SPONSOR_ALIASES)


def _render_transcript_source() -> str:
    lines = [
        "## Transcript source",
        "",
        "`segments.json` for every corpus episode is pulled byte-exact from the source MinusPod instance's `original-segments` endpoint. faster-whisper generated the transcript inside that instance, not the benchmark. Whisper model choice and decoding params affect the transcript, which caps what every benchmarked LLM can find.",
        "",
        "**Whisper config:**",
        "",
        "| Setting | Value |",
        "|---|---|",
    ]
    for k, v in _WHISPER_CONFIG_TABLE:
        lines.append(f"| {k} | {v} |")
    lines += [
        "",
        "**`model.transcribe()` invocation** (`src/transcriber.py` as of corpus transcription, before 2.96.0):",
        "",
        "```python",
        _WHISPER_TRANSCRIBE_SNIPPET,
        "```",
        "",
        "The `initial_prompt` seeded a sponsor vocabulary so Whisper spelled sponsors consistently (`Athletic Greens` rather than `AG1`, `ExpressVPN` rather than `express vpn`). This biased the transcript and therefore what every benchmarked LLM is scored against. 2.96.0 removed the prompt because it dropped 7-17% of each episode's speech on the batched pipeline; the corpus has not been re-transcribed without it.",
        "",
    ]
    sponsors = _seed_sponsors()
    if sponsors is None:
        lines.append("**Sponsor vocabulary:** [unable to import `SEED_SPONSORS` from MinusPod at render time]")
    else:
        with_aliases = sum(1 for s in sponsors if s.get("aliases"))
        total_aliases = sum(len(s.get("aliases") or []) for s in sponsors)
        lines += [
            f"**Sponsor vocabulary** ({len(sponsors)} canonical sponsors, "
            f"{with_aliases} of them with explicit alias spellings totaling {total_aliases} aliases; "
            "from `src/utils/constants.py` `SEED_SPONSORS`).",
            "",
        ]
        rows = [
            (s["name"], ", ".join(f"`{a}`" for a in (s.get("aliases") or [])) or "-", s.get("category") or "-")
            for s in sponsors
        ]
        lines.extend(_render_multi_column_table(rows, headers=["Sponsor", "Aliases", "Category"], num_cols=2))

    aliases_map = _sponsor_aliases()
    if aliases_map is None:
        lines.append("")
        lines.append("**Mishearing corrections:** [unable to import `SPONSOR_ALIASES` from MinusPod at render time]")
    else:
        lines += [
            "",
            f"**Mishearing corrections** ({len(aliases_map)} entries, from `src/utils/constants.py` `SPONSOR_ALIASES`). "
            "Applied after transcription to normalize Whisper output toward the canonical sponsor name. "
            "Unlike the `aliases` column above, which lists intentional alternative spellings "
            "(e.g. `AG1` vs `Athletic Greens`), these entries are mostly Whisper mishearings "
            "(e.g. `a firm` -> `Affirm`, `xerox` -> `Xero`).",
            "",
        ]
        rows = [(f"`{h}`", c) for h, c in sorted(aliases_map.items(), key=lambda kv: kv[0].lower())]
        lines.extend(_render_multi_column_table(rows, headers=["Heard as", "Normalized to"], num_cols=3))
    return "\n".join(lines)


def _md_anchor(heading: str) -> str:
    """GitHub-style markdown anchor: lowercase, strip non-word chars (except
    hyphens), collapse whitespace to single hyphens."""
    s = heading.lower()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"\s+", "-", s.strip())
    return s


def _build_toc(body: str) -> str:
    """Build a Table of Contents from the H2 headings in the rendered body.
    Skips H3+ to keep the ToC scannable. Anchors follow GitHub's slug rules
    so the same Markdown renders correctly on GitHub and in the IDE preview."""
    lines = ["## Table of Contents", ""]
    for raw in body.split("\n"):
        if not raw.startswith("## ") or raw.startswith("## Table of Contents"):
            continue
        title = raw[3:].strip()
        lines.append(f"- [{title}](#{_md_anchor(title)})")
    return "\n".join(lines)


def _render_multi_column_table(items: list[tuple], *, headers: list[str], num_cols: int) -> list[str]:
    """Render a long Markdown table as `num_cols` side-by-side column-groups.

    Each item matches the shape of `headers`. Reading order is column-major within a
    group, then left to right; the last group is padded with empty cells.
    """
    rows_per_col = math.ceil(len(items) / num_cols) if items else 0
    cell_count = len(headers) * num_cols
    header_row = "| " + " | ".join(headers * num_cols) + " |"
    sep = "|" + "|".join(["---"] * cell_count) + "|"
    out = [header_row, sep]
    for r in range(rows_per_col):
        cells: list[str] = []
        for c in range(num_cols):
            idx = c * rows_per_col + r
            if idx < len(items):
                cells.extend(str(x) for x in items[idx])
            else:
                cells.extend([""] * len(headers))
        out.append("| " + " | ".join(cells) + " |")
    return out


def _render_run_metadata(
    calls: list[dict],
    *,
    pricing_snapshot: pricing.PricingSnapshot,
    raw_calls: list[dict] | None = None,
    prompt_source: str = "live",
    addressing_mode: str = "timestamps",
) -> str:
    total_calls = len(calls)
    successful = sum(1 for c in calls if not c.get("error"))
    failed = total_calls - successful
    # Tokens share the spend line's basis (every row ever billed, superseded included).
    billed = raw_calls or calls
    # Decision providers store None when a call's cost is unknown.
    lifetime_actual = sum(float(c.get("total_cost_usd_at_runtime") or 0.0) for c in billed)
    in_tokens = sum(int(c.get("input_tokens") or 0) for c in billed)
    out_tokens = sum(int(c.get("output_tokens") or 0) for c in billed)
    lines = [
        "## Run Metadata",
        "",
        f"- Report generated: {utc_now_iso()}",
        f"- Unique work units (current state, last-write-wins after retries): {total_calls}",
    ]
    if raw_calls is not None and len(raw_calls) != total_calls:
        lines.append(
            f"- Raw rows in calls.jsonl: {len(raw_calls)} "
            f"({len(raw_calls) - total_calls} superseded by later retries; kept for audit)"
        )
    lines += [
        f"- Successful: {successful}",
        f"- Failed: {failed}",
        f"- Lifetime list-price cost (sum of at-runtime costs, includes superseded rows): ${lifetime_actual:.4f}",
        f"- Lifetime tokens (same basis): {in_tokens:,} in + {out_tokens:,} out = {in_tokens + out_tokens:,}",
        "- Note: every input token is priced at list rate. Providers that cache repeated prompts"
        " bill less, and the harness does not record cache hits, so a real invoice"
        " will come in under the figure above.",
        f"- Active pricing snapshot: {pricing_snapshot.captured_at}",
        f"- Addressing mode: {addressing_mode}",
        f"- System prompt: {prompt_source}",
    ]
    return "\n".join(lines)


def _render_accuracy_breakdown(stats: dict[str, ModelStats]) -> str:
    """Per-model precision and recall plus TP/FP/FN counts. F1 hides which side
    a model errs on; this table answers it directly."""
    lines = [
        "## Precision, recall, and FP/FN breakdown",
        "",
        "F1 collapses two failure modes into one number. A precision-leaning model misses ads but rarely flags non-ads. A recall-leaning model catches everything at the cost of false positives.",
        "",
        "### Column key",
        "",
        "| Column | Meaning | Range |",
        "|---|---|---|",
        "| **TP** (true positive) | Predicted an ad and a real ad existed at that span (IoU >= 0.5) | 0 to total truth ads |",
        "| **FP** (false positive) | Predicted an ad where no real ad existed | 0 to total predictions |",
        "| **FN** (false negative) | Missed a real ad entirely (no prediction matched it at IoU >= 0.5) | 0 to total truth ads |",
        "| **Precision** | `TP / (TP + FP)`. Of the ads the model claimed, how many were real? Higher means fewer false positives. | 0.000 to 1.000 |",
        "| **Recall** | `TP / (TP + FN)`. Of the real ads, how many did the model find? Higher means fewer misses. | 0.000 to 1.000 |",
        "",
        "High precision with low recall means the model is cautious: it rarely flags a non-ad but misses real ads. High recall with low precision is the opposite: it catches everything but invents false positives. F1 is the harmonic mean of the two.",
        "",
        "| Model | Precision | Recall | TP | FP | FN |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    rows = sorted(stats.values(), key=lambda s: _avg_f1(s), reverse=True)
    for s in rows:
        if not s.precision_per_episode:
            continue
        p = statistics.fmean(s.precision_per_episode.values())
        r = statistics.fmean(s.recall_per_episode.values())
        lines.append(f"| `{s.model}` | {p:.3f} | {r:.3f} | {s.tp_total} | {s.fp_total} | {s.fn_total} |")
    return "\n".join(lines)


def _render_boundary_accuracy(stats: dict[str, ModelStats]) -> str:
    """Mean absolute error on start / end timestamps for matched ads. A high-F1
    model with a 30s boundary error is unhelpful for any audio editing use case."""
    lines = [
        "## Boundary accuracy",
        "",
        "For ads that match the truth at IoU >= 0.5, how far off were the predicted start and end timestamps? Lower is better. A model can hit F1 cleanly while still being 20s off on every boundary, which hurts any pipeline that cuts the audio.",
        "",
        "MAE is the size of the miss; bias is its direction (mean of predicted minus truth). A negative start bias or positive end bias means the cut extends past the ad and eats surrounding content. The opposite signs leave ad audio in. MinusPod cuts what the model flags, so outward bias over-cuts even when MAE looks acceptable. Near-zero bias with a large MAE means random misses.",
        "",
        "| Model | Start MAE (s) | End MAE (s) | Start bias (s) | End bias (s) |",
        "|---|---:|---:|---:|---:|",
    ]
    rows = sorted(
        [s for s in stats.values() if s.boundary_start_mae is not None],
        key=lambda s: (s.boundary_start_mae or 0) + (s.boundary_end_mae or 0),
    )
    if not rows:
        return ""
    for s in rows:
        lines.append(
            f"| `{s.model}` | {s.boundary_start_mae:.2f} | {s.boundary_end_mae:.2f} "
            f"| {s.boundary_start_bias:+.2f} | {s.boundary_end_bias:+.2f} |"
        )
    return "\n".join(lines)


def _render_calibration_table(calibration: dict[str, list[tuple[float, bool]]]) -> str:
    """Bin self-reported confidence and show the actual hit rate per bin, exposing overconfident
    models (e.g., phi-4 reports ~0.95 on detections that are almost always wrong)."""
    bins = CALIBRATION_BINS
    bin_labels = CALIBRATION_BIN_LABELS
    lines = [
        "## Confidence calibration",
        "",
        "Models report a `confidence` on each detected ad. A well-calibrated model is right ~95% of the time when it claims 0.95. The table bins each model's predictions and shows the actual hit rate (true positives at IoU >= 0.5). A bin near 1.0 is well-calibrated; a low rate on a high count means the model is overconfident.",
        "",
        "| Model | " + " | ".join(bin_labels) + " | total |",
        "|---|" + "|".join(["---:"] * (len(bin_labels) + 1)) + "|",
    ]
    for model in sorted(calibration):
        pairs = calibration[model]
        if not pairs:
            continue
        cells = []
        total_n = 0
        for lo, hi in bins:
            ins = [t for c, t in pairs if lo <= c < hi]
            n = len(ins)
            total_n += n
            if n == 0:
                cells.append("--")
            else:
                hit = sum(1 for t in ins if t) / n
                cells.append(f"{hit:.2f} (n={n})")
        lines.append(f"| `{model}` | " + " | ".join(cells) + f" | {total_n} |")
    lines += ["", "See `report_assets/calibration.svg` for the reliability diagram."]
    return "\n".join(lines)


def _render_latency_tail(stats: dict[str, ModelStats]) -> str:
    """Full latency percentile table including p99 and max, not just p50/p95.
    The tail is what matters for production capacity planning."""
    lines = [
        "## Latency tail",
        "",
        "Median latency hides outliers. p99 and max determine queue depth and worst-case wait. For OpenRouter-routed models the tail also reflects upstream provider load, not just model compute.",
        "",
        "| Model | p50 | p90 | p95 | p99 | max |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    rows = sorted(stats.values(), key=lambda s: s.p50_call_latency_ms)
    for s in rows:
        lines.append(
            f"| `{s.model}` | {s.p50_call_latency_ms / 1000:.2f}s | {s.p90_call_latency_ms / 1000:.2f}s | "
            f"{s.p95_call_latency_ms / 1000:.2f}s | {s.p99_call_latency_ms / 1000:.2f}s | {s.max_call_latency_ms / 1000:.2f}s |"
        )
    return "\n".join(lines)


def _render_cost_breakdown(stats: dict[str, ModelStats]) -> str:
    """Input vs output share of each model's per-episode cost. Output-heavy
    rows are paying for verbosity or chain-of-thought, not transcript size."""
    rows = sorted(
        [s for s in stats.values() if s.input_episode_cost + s.output_episode_cost > 0
         and not s.native_unknown_cost_requests],
        key=lambda s: -(s.input_episode_cost + s.output_episode_cost),
    )
    if not rows:
        return ""
    lines = [
        "## Cost breakdown (input vs output)",
        "",
        "Where each model's per-episode dollars go, at the same pricing snapshot as every other table. Every model reads the same transcripts, so input cost varies only with the provider's input price. Output cost varies with how much the model writes. A high output share on a modest total usually means reasoning tokens, and a cheap per-token model can still land mid-table by writing thousands of them. Failed calls are excluded, as in the cost column elsewhere.",
        "",
        "| Model | Cost / episode | Input | Output | Output share |",
        "|---|---:|---:|---:|---:|",
    ]
    for s in rows:
        total = s.input_episode_cost + s.output_episode_cost
        lines.append(
            f"| `{s.model}` | ${total:.4f} | ${s.input_episode_cost:.4f} "
            f"| ${s.output_episode_cost:.4f} | {s.output_episode_cost / total * 100:.0f}% |"
        )
    return "\n".join(lines)


def _render_token_efficiency(stats: dict[str, ModelStats]) -> str:
    """Output tokens per detected ad. Reasoning-style models burn through
    output budget on chain-of-thought even when finding only 1-2 ads, and that
    cost shows up here even if total cost looks competitive."""
    lines = [
        "## Output token efficiency",
        "",
        "Output tokens spent per detected ad. Lower is more concise: the model finds an ad and returns the JSON. Higher means text the parser discards, which costs money whether or not the answer is right. Cost / TP is the cost of one pass over the corpus divided by the true positives found in that pass.",
        "",
        "| Model | Total output tokens | Ads detected | Tokens / ad | Cost / TP |",
        "|---|---:|---:|---:|---:|",
    ]
    rows = sorted(stats.values(), key=lambda s: (s.tokens_per_detected_ad or float("inf")))
    for s in rows:
        if s.tokens_per_detected_ad is None:
            continue
        ctp = f"${s.cost_per_tp:.4f}" if s.cost_per_tp is not None else "n/a"
        lines.append(
            f"| `{s.model}` | {s.output_tokens_total:,} | {s.detected_ads_total} | {s.tokens_per_detected_ad:.0f} | {ctp} |"
        )
    return "\n".join(lines)


def _render_trial_variance(stats: dict[str, ModelStats]) -> str:
    """Mean F1 stdev across trials per (model, episode). At temperature 0.0
    you'd expect low variance. High variance means the model isn't actually
    deterministic at temp=0 and a single-trial number can't be trusted."""
    rows = sorted(stats.values(), key=lambda s: _avg_f1(s), reverse=True)
    lines = [
        "## Trial variance (determinism check)",
        "",
        "All trials run at temperature 0.0, so a stable model should show F1 stdev near zero across trials. Higher numbers mean the model is non-deterministic even at temp=0, and a single trial's number can't be trusted.",
        "",
        "| Model | Mean F1 stdev across episodes | Highest single-episode stdev |",
        "|---|---:|---:|",
    ]
    for s in rows:
        if not s.f1_stdev_per_episode:
            continue
        mean_sd = statistics.fmean(s.f1_stdev_per_episode.values())
        max_sd = max(s.f1_stdev_per_episode.values())
        lines.append(f"| `{s.model}` | {mean_sd:.4f} | {max_sd:.4f} |")
    return "\n".join(lines)


def _render_cross_model_agreement(
    agreement: dict[tuple[str, int], dict[str, int]],
    stats: dict[str, ModelStats],
    episodes: list[Episode],
) -> str:
    """For each (episode, window) tuple, count how many distinct models flagged
    at least one ad. Windows where all models agree are easy; windows where
    only a couple flag are either edge cases or noise."""
    if not agreement:
        return ""
    n_models = len(stats)
    bins = Counter()
    for (_, _), per_model in agreement.items():
        n_voted = sum(1 for v in per_model.values() if v > 0)
        bins[n_voted] += 1
    total_windows = sum(bins.values())
    lines = [
        "## Cross-model agreement",
        "",
        f"For each of the {total_windows} (episode, window, trial-equivalent) entries, how many of the {n_models} active models predicted at least one ad? High-agreement windows are clear ads or clear non-ads. Low-agreement windows are where models disagree and are candidates for ensemble voting.",
        "",
        "| Models predicting an ad | Window count | Share |",
        "|---:|---:|---:|",
    ]
    for k in sorted(bins):
        share = bins[k] / total_windows if total_windows else 0
        lines.append(f"| {k} of {n_models} | {bins[k]} | {share * 100:.1f}% |")
    lines += [
        "",
        "Rows near the top are windows where the field disagrees (most models said no, a few said yes, usually false positives). Rows near the bottom are windows where the field broadly agrees (typical of clear sponsor reads).",
        "",
        "### Per-model alignment with consensus",
        "",
        f"Same data per model. The **majority** for a window is whether more than half of the {n_models} active models flagged an ad. Each model either voted with the majority or against it, giving four buckets:",
        "",
        "- **with-yes**: this model voted yes, majority also voted yes (likely true positive)",
        "- **with-no**: this model voted no, majority also voted no (likely true negative)",
        "- **broke-yes**: this model voted yes, majority voted no (likely false positive / hallucination)",
        "- **broke-no**: this model voted no, majority voted yes (likely missed real ad)",
        "",
        "Alignment rate is `(with-yes + with-no) / total`. Low alignment means the model often disagrees with the consensus, which is brilliance or noise depending on whether those disagreements are where its F1 wins or loses.",
        "",
        "| Model | with-yes | with-no | broke-yes | broke-no | Alignment |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    per_model = _per_model_alignment(agreement, n_models)
    for row in sorted(per_model, key=lambda r: -r["alignment"]):
        lines.append(
            f"| `{row['model']}` | {row['with_yes']} | {row['with_no']} | "
            f"{row['broke_yes']} | {row['broke_no']} | {row['alignment'] * 100:.1f}% |"
        )
    fp_windows = _render_fp_windows(agreement, n_models, episodes)
    if fp_windows:
        lines += [""] + fp_windows
    return "\n".join(lines)


def _render_fp_windows(
    agreement: dict[tuple[str, int], dict[str, int]],
    n_models: int,
    episodes: list[Episode],
) -> list[str]:
    """Windows with no truth ad that many models flagged anyway. High-consensus
    rows are either ad-like content worth validator tuning or a truth-file miss."""
    top_n = 15
    eps = {e.ep_id: e for e in episodes}
    rows = []
    for (ep_id, widx), per_model in agreement.items():
        ep = eps.get(ep_id)
        if ep is None or widx >= len(ep.windows):
            continue
        w = ep.windows[widx]
        if any(ad.end > w.start and ad.start < w.end for ad in ep.truth.ads):
            continue
        n_voted = sum(1 for v in per_model.values() if v > 0)
        if n_voted >= 2:
            rows.append((n_voted, ep_id, widx, w))
    if not rows:
        return []
    rows.sort(key=lambda r: (-r[0], r[1], r[2]))
    lines = [
        "### Windows flagged with no truth ad",
        "",
        f"The other side of the histogram: windows the ground truth marks ad-free, ranked by how many of the {n_models} models flagged them anyway (in at least one trial). A window near the top either resembles an ad, which precision-focused validator rules should train against, or is a spot the truth file missed. These are the first windows worth a manual re-listen, since on a corpus this size a single mislabeled window moves scores. No-ad control episodes are included and tagged.",
        "",
        "| Episode | Window | Span | Models flagging |",
        "|---|---:|---|---:|",
    ]
    for n_voted, ep_id, widx, w in rows[:top_n]:
        tag = " (no-ad control)" if eps[ep_id].truth.is_no_ad_episode else ""
        lines.append(
            f"| `{ep_id}`{tag} | {widx} | {w.start:.0f}-{w.end:.0f}s | {n_voted} of {n_models} |"
        )
    if len(rows) > top_n:
        lines.append(f"\n... and {len(rows) - top_n} more with 2+ votes.")
    return lines


def _render_detection_buckets(
    detection_buckets: dict[str, dict[str, dict[str, list[bool]]]],
) -> str:
    """Detection rate per (model, ad-length bucket) and (model, ad-position
    bucket). Surfaces whether models systematically miss short ads or post-roll
    spots."""
    if not detection_buckets:
        return ""
    sample_model = next(iter(detection_buckets.values()))
    length_labels = sorted(sample_model.get("length", {}).keys()) if "length" in sample_model else []
    position_labels = ["pre-roll (<10%)", "mid-roll (10-90%)", "post-roll (>90%)"]
    position_labels = [p for p in position_labels if p in sample_model.get("position", {})]
    lines = [
        "## Detection rate by ad characteristic",
        "",
        "Aggregate detection rates can hide blind spots. For each model, this is the fraction of truth ads in each bucket that were detected (matched at IoU >= 0.5).",
        "",
    ]
    if length_labels:
        lines += [
            "### By ad length",
            "",
            "Truth ads bucketed by duration: short (<30s), medium (30-90s), long (>=90s). Cells show the detection rate (fraction of truth ads in that bucket the model caught) with the sample size `n`, so a 1.00 on a 2-ad bucket isn't over-weighted.",
            "",
            "| Model | " + " | ".join(length_labels) + " |",
            "|---|" + "|".join(["---:"] * len(length_labels)) + "|",
        ]
        for model in sorted(detection_buckets):
            buckets = detection_buckets[model].get("length", {})
            cells = []
            for label in length_labels:
                hits = buckets.get(label, [])
                if not hits:
                    cells.append("--")
                else:
                    rate = sum(hits) / len(hits)
                    cells.append(f"{rate:.2f} (n={len(hits)})")
            lines.append(f"| `{model}` | " + " | ".join(cells) + " |")
        lines.append("")

    if position_labels:
        lines += [
            "### By ad position",
            "",
            "Truth ads bucketed by where they fall in the episode: pre-roll (first 10%), mid-roll (10-90%), post-roll (last 10%). Cells use the same detection-rate-with-`n` format as ad length.",
            "",
            "| Model | " + " | ".join(position_labels) + " |",
            "|---|" + "|".join(["---:"] * len(position_labels)) + "|",
        ]
        for model in sorted(detection_buckets):
            buckets = detection_buckets[model].get("position", {})
            cells = []
            for label in position_labels:
                hits = buckets.get(label, [])
                if not hits:
                    cells.append("--")
                else:
                    rate = sum(hits) / len(hits)
                    cells.append(f"{rate:.2f} (n={len(hits)})")
            lines.append(f"| `{model}` | " + " | ".join(cells) + " |")
    return "\n".join(lines)

