# MinusPod LLM Benchmark Report

## Table of Contents

- [Metric Key](#metric-key)
- [TL;DR](#tldr)
- [Charts](#charts)
- [Failures and provider issues](#failures-and-provider-issues)
- [Precision, recall, and FP/FN breakdown](#precision-recall-and-fpfn-breakdown)
- [Boundary accuracy](#boundary-accuracy)
- [Confidence calibration](#confidence-calibration)
- [Latency tail](#latency-tail)
- [Output token efficiency](#output-token-efficiency)
- [Cost breakdown (input vs output)](#cost-breakdown-input-vs-output)
- [Trial variance (determinism check)](#trial-variance-determinism-check)
- [Cross-model agreement](#cross-model-agreement)
- [Detection rate by ad characteristic](#detection-rate-by-ad-characteristic)
- [Quick Comparison](#quick-comparison)
- [Detailed Results](#detailed-results)
- [Methodology](#methodology)
- [Transcript source](#transcript-source)
- [Run Metadata](#run-metadata)

## Metric Key

| Metric | Range | Direction | What it means |
|--------|-------|-----------|---------------|
| **F1 (accuracy)** | 0 to 1 | higher is better | Combined score of precision and recall against the human-verified ground-truth ad spans. F1 = 0 means the model found nothing right; F1 = 1 means it found every ad with the correct boundaries. Uses IoU >= 0.5 (predicted span must overlap truth span by at least half) to count a match, after both sides are canonicalized to per-break spans. |
| **Cost / episode** | USD | lower is better | Average dollars per episode at the current pricing snapshot. Recomputed from token counts so all rows compare at the same prices regardless of when the call ran. |
| **F1 / $** | ratio | higher is better | F1 divided by cost-per-episode. Cheap accurate models score highest. Free-tier models (when the roster has any) are rank-listed separately because the ratio is undefined. |
| **p50 / p95 latency** | seconds | lower is better, with caveats | Median (p50) and tail (p95) wall-clock response time. **Note**: for models routed through OpenRouter (everything except `claude-*`), this includes OpenRouter's queueing and upstream-provider latency, not just the model itself. Treat as a load/availability indicator, not a model-quality signal. |
| **JSON compliance** | 0 to 1 | higher is better | How cleanly responses parsed, averaged over calls. 1.0 = always the requested shape; lower = an unrequested object wrapper, markdown fences, extra fields like `sponsor`, or a regex fallback to extract. A response cut off at max_tokens is left out of this score and counted under the truncated flag. Calls made in json_object mode ask for `{"ads": [...]}`, so that wrapper scores 1.0 there and counts as a deviation only on older calls that asked for a bare array. Rows marked (decision) are decision models: they answer yes or no per transcript line and return no JSON, so JSON compliance does not apply to them. |
| **No-ad episode** | PASS / FAIL | PASS desired | Negative-control test on the 2 episode(s) verified to contain no ads (`ep-ai-cloud-essentials-e8dc897fbd6b`, `ep-oxide-and-friends-ce789ff5b62e`). PASS = zero predictions across all 16 of their windows. FAIL = the model false-positived on a non-ad segment, with the FP count shown. |
| **F1 stdev** | 0 to 1 | lower means more consistent | Standard deviation of F1 across the 17 ad-bearing episodes. High stdev = inconsistent across content types. |
| **Moderation blocked** | 0 to 100% | 0 desired | Share of attempted calls the provider refused on content grounds. Refused windows never reach scoring, so any non-zero value means that model's F1 was computed on a subset of the corpus and is not comparable to an unblocked row. |
| **JSON mode** | `native` / `prompt-inject` / `mixed` | -- | How the model received its JSON-output instruction. `native` = provider accepted `response_format=json_object` for at least 95% of calls; `prompt-inject` = provider rejected it and the runner fell back to instructing JSON in the prompt for at least 95% of calls; `mixed` = neither path crossed the threshold (sample mostly comes from intermittent provider rejections). Reads from `json_format_used` in `calls.jsonl`. Useful when picking a model whose provider may not support native JSON mode -- a strong `JSON compliance` score from a `prompt-inject` model carries different weight than the same score from a `native` model. |

### Glossary

- **IoU (intersection over union)**: how much two time ranges overlap, `(overlap) / (union)`. 0 is no overlap, 1 is identical ranges. IoU >= 0.5 is the threshold for a predicted ad to match a truth ad.
- **Per-break canonicalization**: before matching, predicted and truth spans less than 15 seconds apart are merged, so one span is one contiguous ad break. This mirrors the detection prompt's merge rule, so a model that reports one break as several adjacent spots isn't penalized.
- **Trial**: each (model, episode) pair runs 5 trials at temperature 0.0 to surface non-determinism. Tables show F1 averaged across trials.
- **Window**: each episode is split into 10-minute sliding windows that overlap by 3 minutes, and the model judges each window independently. Window predictions are stitched together for episode-level scoring.
- **Schema violations**: number of responses with a missing required field, wrong type, or extra key. This doesn't tank F1 but signals brittleness.
- **Extraction method**: the route the parser took to recover the ad list. `json_array_direct` is the cleanest; `regex_*` methods mean the JSON itself was malformed and the parser fell back to text matching.


## TL;DR

![F0.5 score per model, December 2026 run](report_assets/adbench.webp)

### Best Accuracy (F0.5 @ IoU >= 0.5)

Models ranked by F0.5 (precision weighted 2x recall) against human-verified ground truth. MinusPod cuts what it flags, so a false positive (cutting real content) costs more than a false negative (leaving an ad in), and F0.5 penalizes it more. A model shares the tier above it unless it scores consistently lower across the same episodes (paired one-sided t-test, 95%). Models that trade wins episode to episode share a tier, so order within a tier is not meaningful on this 17-episode corpus. Flags caveat a model without changing its rank. `truncated N%` is the share of calls cut off at max_tokens, which score as no ads found. `fenced JSON` and `brittle JSON` both mean JSON compliance is under 0.90. Fenced means the only fault is a markdown code fence around valid JSON, which the parser reads. Brittle covers every other kind of recovery. `max_tokens N on P% of calls` means those calls were cut off and rerun with a higher output cap than the app's default. The row describes an install that raises the detection token limit.

| Tier | Model | F0.5 | 95% CI | Precision | Recall | F1 | Cost / episode | p50 latency | JSON compliance | Flags |
|------|-------|------|--------|-----------|--------|----|----------------|-------------|-----------------|-------|
| A | `claude-opus-5-6` | 0.920 | +/-0.082 | 0.917 | 0.967 | 0.929 | $0.4879 | 1.0s | 1.00 |  |
| A | `nvidia/nemotron-3.5-super-vl` | 0.892 | +/-0.070 | 0.893 | 0.911 | 0.895 | $0.0294 | 4.3s | 1.00 | (!) max_tokens 16384 on 28% of calls |
| A | `google/gemini-4-neon` | 0.884 | +/-0.094 | 0.879 | 0.939 | 0.896 | $0.4879 | 10.1s | 1.00 | (!) max_tokens 16384 on 8% of calls |
| A | `anthropic/claude-sonnet-5.6` | 0.883 | +/-0.098 | 0.882 | 0.923 | 0.889 | $0.2601 | 2.5s | 1.00 |  |
| A | `claude-fable-5-2` | 0.878 | +/-0.092 | 0.874 | 0.929 | 0.889 | $1.0624 | 1.8s | 1.00 |  |
| A | `meta/muse-spark-1.3` | 0.874 | +/-0.099 | 0.872 | 0.906 | 0.880 | $0.1705 | 6.4s | 1.00 | (!) max_tokens 16384 on 5% of calls |
| B | `claude-haiku-4-5-20251001` | 0.864 | +/-0.101 | 0.855 | 0.950 | 0.882 | $0.0928 | 0.5s | 0.60 | (!) fenced JSON |
| B | `google/gemini-helium` | 0.859 | +/-0.111 | 0.859 | 0.890 | 0.864 | $0.2317 | 6.6s | 1.00 |  |
| B | `google/gemini-3.8-flash` | 0.854 | +/-0.097 | 0.852 | 0.891 | 0.861 | $0.1270 | 7.1s | 1.00 |  |
| B | `qwen/qwen4-35b-a3b` | 0.840 | +/-0.105 | 0.833 | 0.916 | 0.856 | $0.0025 | 1.4s | 1.00 |  |
| B | `anthropic/claude-haiku-5.5` | 0.838 | +/-0.107 | 0.826 | 0.934 | 0.860 | $0.0144 | 2.2s | 1.00 |  |
| B | `google/gemini-3.5-flash-lite` | 0.837 | +/-0.108 | 0.831 | 0.916 | 0.852 | $0.0259 | 0.9s | 1.00 |  |
| B | `mistralai/mistral-large-4-0` | 0.836 | +/-0.099 | 0.829 | 0.905 | 0.852 | $0.1274 | 11.9s | 1.00 | (!) max_tokens 16384 on 32% of calls |
| B | `qwen/qwen4-max` | 0.834 | +/-0.108 | 0.823 | 0.924 | 0.856 | $0.1337 | 3.3s | 1.00 |  |
| B | `meta/muse-ember-1.1` | 0.833 | +/-0.112 | 0.823 | 0.919 | 0.853 | $0.0148 | 3.5s | 1.00 | (!) max_tokens 16384 on 16% of calls |
| B | `openai/gpt-6.3-astra` | 0.831 | +/-0.123 | 0.816 | 0.933 | 0.858 | $0.6104 | 2.2s | 1.00 | (!) fails no-ad control |
| B | `openai/gpt-6.2-sol` | 0.828 | +/-0.110 | 0.817 | 0.919 | 0.851 | $0.1535 | 1.4s | 1.00 |  |
| B | `openai/gpt-6-luna` | 0.826 | +/-0.120 | 0.813 | 0.930 | 0.851 | $0.0095 | 3.4s | 1.00 |  |
| B | `google/gemma-4-31b-it` | 0.822 | +/-0.134 | 0.810 | 0.904 | 0.845 | $0.0162 | 0.9s | 1.00 | (!) fails no-ad control |
| B | `z-ai/glm-5.3-flash` | 0.814 | +/-0.100 | 0.815 | 0.873 | 0.821 | $0.0206 | 4.3s | 1.00 | (!) max_tokens 16384 on 14% of calls (!) fails no-ad control |
| B | `z-ai/glm-5.4` | 0.813 | +/-0.113 | 0.800 | 0.921 | 0.839 | $0.1799 | 3.5s | 1.00 | (!) max_tokens 16384 on 8% of calls |
| B | `openai/gpt-6.1-terra` | 0.813 | +/-0.117 | 0.801 | 0.899 | 0.835 | $0.0806 | 2.4s | 1.00 | (!) fails no-ad control |
| B | `mistralai/mistral-5-flash` | 0.803 | +/-0.115 | 0.791 | 0.903 | 0.828 | $0.0095 | 2.6s | 1.00 | (!) max_tokens 16384 on 6% of calls |
| B | `deepseek/deepseek-v4-pro-0813` | 0.802 | +/-0.110 | 0.790 | 0.906 | 0.826 | $0.0815 | 2.7s | 1.00 | (!) max_tokens 16384 on 16% of calls (!) fails no-ad control |
| B | `x-ai/grok-4.7` | 0.799 | +/-0.120 | 0.788 | 0.892 | 0.822 | $0.4359 | 19.4s | 1.00 | (!) fails no-ad control |
| B | `jev-latest (decision)` | 0.788 | +/-0.148 | 0.849 | 0.678 | 0.733 | $0.0047 | 0.5s | n/a |  |
| B | `google/gemini-decision-2 (decision)` | 0.779 | +/-0.142 | 0.826 | 0.672 | 0.729 | $0.0119 | 2.0s | n/a |  |
| C | `thinkingmachines/inkling-2-small` | 0.777 | +/-0.115 | 0.760 | 0.912 | 0.810 | $0.0289 | 4.0s | 1.00 | (!) max_tokens 16384 on 22% of calls |
| C | `qwen/qwen3.8-flash` | 0.772 | +/-0.120 | 0.754 | 0.910 | 0.806 | $0.0255 | 16.2s | 1.00 | (!) max_tokens 16384 on 23% of calls (!) fails no-ad control |
| C | `thinkingmachines/inkling-2-mini` | 0.767 | +/-0.120 | 0.774 | 0.813 | 0.770 | $0.0064 | 7.4s | 1.00 | (!) truncated 8% (!) max_tokens 16384 on 32% of calls |
| C | `deepseek/deepseek-v4.1-flash-1214` | 0.762 | +/-0.120 | 0.738 | 0.936 | 0.807 | $0.0169 | 1.7s | 1.00 | (!) max_tokens 16384 on 6% of calls |
| C | `openai/gpt-6-luna-decisions (decision)` | 0.752 | +/-0.144 | 0.773 | 0.703 | 0.728 | $0.0169 | 1.7s | n/a |  |
| C | `liquid/d1.3 (decision)` | 0.749 | +/-0.154 | 0.789 | 0.648 | 0.703 | unknown | 2.7s | n/a |  |
| C | `perplexity/pplx-decider-v1.2 (decision)` | 0.748 | +/-0.157 | 0.770 | 0.685 | 0.721 | unknown | 3.0s | n/a |  |
| C | `cloudflare/clef-2 (decision)` | 0.741 | +/-0.145 | 0.777 | 0.649 | 0.699 | $0.0384 | 2.3s | n/a |  |
| C | `baseten/bison-1 (decision)` | 0.720 | +/-0.171 | 0.745 | 0.665 | 0.693 | unknown | 10.2s | n/a |  |
| D | `google/gemma-4-26b-a4b-it` | 0.708 | +/-0.099 | 0.678 | 0.922 | 0.761 | $0.0052 | 0.6s | 1.00 | (!) fails no-ad control |
| D | `microsoft/microsoft-decision-1.1 (decision)` | 0.583 | +/-0.194 | 0.647 | 0.458 | 0.521 | $0.0042 | 1.6s | n/a |  |
| E | `nvidia/nemotron-3.5-lightning (free variant available)` | 0.480 | +/-0.163 | 0.549 | 0.381 | 0.423 | $0.0123 | 25.6s | 1.00 | (!) truncated 26% (!) max_tokens 16384 on 72% of calls |

### Best Value (F0.5 per dollar)

Paid-tier only, ranked by F0.5 per dollar. Free-tier models are excluded because F0.5 / 0 is undefined (none in this roster cost $0.00; rows with a free variant are also listed under Best Free-Tier below). This table has no confidence tiers, but the reliability flags still apply.

| Rank | Model | F0.5/$ | F0.5 | F1 | Cost / episode | Flags |
|------|-------|--------|------|----|----------------|-------|
| 1 | `qwen/qwen4-35b-a3b` | 338.32 | 0.840 | 0.856 | $0.0025 |  |
| 2 | `jev-latest (decision)` | 168.46 | 0.788 | 0.733 | $0.0047 |  |
| 3 | `microsoft/microsoft-decision-1.1 (decision)` | 137.70 | 0.583 | 0.521 | $0.0042 |  |
| 4 | `google/gemma-4-26b-a4b-it` | 135.16 | 0.708 | 0.761 | $0.0052 | (!) fails no-ad control |
| 5 | `thinkingmachines/inkling-2-mini` | 120.56 | 0.767 | 0.770 | $0.0064 | (!) truncated 8% (!) max_tokens 16384 on 32% of calls |
| 6 | `openai/gpt-6-luna` | 86.79 | 0.826 | 0.851 | $0.0095 |  |
| 7 | `mistralai/mistral-5-flash` | 84.42 | 0.803 | 0.828 | $0.0095 | (!) max_tokens 16384 on 6% of calls |
| 8 | `google/gemini-decision-2 (decision)` | 65.23 | 0.779 | 0.729 | $0.0119 |  |
| 9 | `anthropic/claude-haiku-5.5` | 58.30 | 0.838 | 0.860 | $0.0144 |  |
| 10 | `meta/muse-ember-1.1` | 56.27 | 0.833 | 0.853 | $0.0148 | (!) max_tokens 16384 on 16% of calls |
| 11 | `google/gemma-4-31b-it` | 50.79 | 0.822 | 0.845 | $0.0162 | (!) fails no-ad control |
| 12 | `deepseek/deepseek-v4.1-flash-1214` | 45.14 | 0.762 | 0.807 | $0.0169 | (!) max_tokens 16384 on 6% of calls |
| 13 | `openai/gpt-6-luna-decisions (decision)` | 44.41 | 0.752 | 0.728 | $0.0169 |  |
| 14 | `z-ai/glm-5.3-flash` | 39.47 | 0.814 | 0.821 | $0.0206 | (!) max_tokens 16384 on 14% of calls (!) fails no-ad control |
| 15 | `nvidia/nemotron-3.5-lightning (free variant available)` | 39.20 | 0.480 | 0.423 | $0.0123 | (!) truncated 26% (!) max_tokens 16384 on 72% of calls |
| 16 | `google/gemini-3.5-flash-lite` | 32.32 | 0.837 | 0.852 | $0.0259 |  |
| 17 | `nvidia/nemotron-3.5-super-vl` | 30.38 | 0.892 | 0.895 | $0.0294 | (!) max_tokens 16384 on 28% of calls |
| 18 | `qwen/qwen3.8-flash` | 30.29 | 0.772 | 0.806 | $0.0255 | (!) max_tokens 16384 on 23% of calls (!) fails no-ad control |
| 19 | `thinkingmachines/inkling-2-small` | 26.89 | 0.777 | 0.810 | $0.0289 | (!) max_tokens 16384 on 22% of calls |
| 20 | `cloudflare/clef-2 (decision)` | 19.28 | 0.741 | 0.699 | $0.0384 |  |
| 21 | `openai/gpt-6.1-terra` | 10.09 | 0.813 | 0.835 | $0.0806 | (!) fails no-ad control |
| 22 | `deepseek/deepseek-v4-pro-0813` | 9.84 | 0.802 | 0.826 | $0.0815 | (!) max_tokens 16384 on 16% of calls (!) fails no-ad control |
| 23 | `claude-haiku-4-5-20251001` | 9.31 | 0.864 | 0.882 | $0.0928 | (!) fenced JSON |
| 24 | `google/gemini-3.8-flash` | 6.72 | 0.854 | 0.861 | $0.1270 |  |
| 25 | `mistralai/mistral-large-4-0` | 6.56 | 0.836 | 0.852 | $0.1274 | (!) max_tokens 16384 on 32% of calls |
| 26 | `qwen/qwen4-max` | 6.23 | 0.834 | 0.856 | $0.1337 |  |
| 27 | `openai/gpt-6.2-sol` | 5.40 | 0.828 | 0.851 | $0.1535 |  |
| 28 | `meta/muse-spark-1.3` | 5.13 | 0.874 | 0.880 | $0.1705 | (!) max_tokens 16384 on 5% of calls |
| 29 | `z-ai/glm-5.4` | 4.52 | 0.813 | 0.839 | $0.1799 | (!) max_tokens 16384 on 8% of calls |
| 30 | `google/gemini-helium` | 3.71 | 0.859 | 0.864 | $0.2317 |  |
| 31 | `anthropic/claude-sonnet-5.6` | 3.40 | 0.883 | 0.889 | $0.2601 |  |
| 32 | `claude-opus-5-6` | 1.89 | 0.920 | 0.929 | $0.4879 |  |
| 33 | `x-ai/grok-4.7` | 1.83 | 0.799 | 0.822 | $0.4359 | (!) fails no-ad control |
| 34 | `google/gemini-4-neon` | 1.81 | 0.884 | 0.896 | $0.4879 | (!) max_tokens 16384 on 8% of calls |
| 35 | `openai/gpt-6.3-astra` | 1.36 | 0.831 | 0.858 | $0.6104 | (!) fails no-ad control |
| 36 | `claude-fable-5-2` | 0.83 | 0.878 | 0.889 | $1.0624 |  |

### Best Free-Tier (F0.5)

Models that cost $0.00, ranked by F0.5 with the same CI and flags as Best Accuracy. Tiers are computed within the free-tier set, so a tier letter here is not comparable to one in Best Accuracy. Free-tier eligibility on OpenRouter depends on the attribution headers the benchmark sends (`HTTP-Referer`, `X-Title`); without them a model shown as free may bill on your deployment. Rows marked (free variant available) were measured on the paid route; the free route has daily request limits and was slower in testing.

| Tier | Model | F0.5 | 95% CI | Precision | Recall | F1 | p50 latency | JSON compliance | Flags |
|------|-------|------|--------|-----------|--------|----|-------------|-----------------|-------|
| A | `nvidia/nemotron-3.5-lightning (free variant available)` | 0.480 | +/-0.163 | 0.549 | 0.381 | 0.423 | 25.6s | 1.00 | (!) truncated 26% (!) max_tokens 16384 on 72% of calls |

## Charts

### Cost vs F1 (Pareto)

Each model is one colored point. Upper-left is the sweet spot (accurate, cheap) and lower-left is unhelpful (expensive, inaccurate). The legend lists each model's color with its F1 and cost per episode.

![Cost vs F1 by model](report_assets/pareto.svg)

Source data: [Best Accuracy](#best-accuracy-f05--iou--05), [Best Value](#best-value-f05-per-dollar)

### Accuracy vs latency

F0.5 (y) against p50 latency (x, log scale). Where the Pareto chart shows dollars, this one shows wall-clock time. Upper-left is accurate and fast. MinusPod's pipeline is offline, so a slow accurate model is usable, but the chart shows which models force a tradeoff. The OpenRouter latency caveat from the Metric Key applies.

![Accuracy vs latency by model](report_assets/accuracy_latency.svg)

Source data: [Best Accuracy](#best-accuracy-f05--iou--05) (F0.5), [Latency tail](#latency-tail) (p50)

### JSON schema compliance

How cleanly each model's responses parsed. Below 1.0, the parser had to recover from markdown fences, unrequested object wrappers, or extra fields.

![JSON compliance per model](report_assets/compliance.svg)

Source data: [Per-Model Detail](#per-model-detail) (`JSON compliance` field)

### F1 by episode (heatmap)

F1 score for each (model, episode) pair. Greener is more accurate. The no-ad episodes are excluded because they are PASS/FAIL negative controls with no F1.

![F1 score per model and episode](report_assets/episodes.svg)

Source data: [Quick Comparison](#quick-comparison), [Per-Episode Detail](#per-episode-detail)

### Confidence calibration (heatmap)

One row per model, one column per self-reported confidence bin. Cell text is the actual hit rate at that bin plus the sample size; cell color is the calibration error (actual minus bin midpoint). Red cells mean the model claimed high confidence but was usually wrong; green is well-calibrated; blue is underconfident. Empty cells mean no predictions in that bin. Models are sorted from most overconfident (top) to most underconfident (bottom).

![Confidence calibration per model](report_assets/calibration.svg)

Source data: [Confidence calibration](#confidence-calibration) table

### Latency percentiles

p50, p90, p99, and max per model on a log scale. The gap between p99 and max shows how heavy the tail is. For OpenRouter-routed models, the tail also includes upstream provider load.

![Latency percentiles per model](report_assets/latency_tail.svg)

Source data: [Latency tail](#latency-tail) table

### Cross-model agreement (window distribution)

Histogram of how many models flagged at least one ad per (episode, window). The left side is windows nobody flagged (clear non-ad content), the right side is windows everyone flagged (clear sponsor reads). Bars in the middle are contested (some models said yes, some said no) and are candidates for ensemble voting or manual review. The bars don't show which models contributed; the next chart breaks it down per model.

![Cross-model agreement histogram](report_assets/agreement.svg)

Source data: [Cross-model agreement](#cross-model-agreement) table

### Per-model alignment with majority

Stacked horizontal bar per model. Green and blue segments are windows where the model voted with the majority (true positives and true negatives). Orange is windows where it voted yes and most others voted no (likely false positive or hallucination). Red is windows where it voted no and most others voted yes (likely missed real ad). The right-edge label is the alignment rate. Low alignment is insight or noise, depending on whether the calls that broke from consensus were right.

![Per-model alignment with majority](report_assets/alignment.svg)

Source data: [Per-model alignment with consensus](#per-model-alignment-with-consensus) table

### Precision vs Recall (with F1 isocurves)

Scatter of precision (y) vs recall (x) for each model. Dashed gray lines are F1 isocurves; points on the same dashed line have the same F1. Top-right is ideal (high precision and high recall), top-left is cautious (high precision, low recall), and bottom-right is greedy (high recall, low precision). Pick a precision-leaning model where false positives are expensive and a recall-leaning one where completeness comes first.

![Precision vs recall scatter](report_assets/precision_recall.svg)

Source data: [Precision, recall, and FP/FN breakdown](#precision-recall-and-fpfn-breakdown) table

### Boundary accuracy (start + end MAE)

Stacked horizontal bars per model: blue is mean absolute error on the predicted ad start in seconds, orange is the same for end. Total error is labeled at the right, sorted ascending so the cleanest boundaries are on top. Skewed bars (start much larger than end, or the reverse) mean the model systematically overshoots on one side. This matters if you cut audio downstream.

![Boundary MAE per model](report_assets/boundary.svg)

Source data: [Boundary accuracy](#boundary-accuracy) table

### Token efficiency vs F1

Scatter of output tokens per detected ad (x, log scale) vs F1 (y). Upper-left is the efficient zone: high accuracy with few output tokens. Right-side points are reasoning-heavy models that emit chain-of-thought alongside their JSON. A model far right at modest F1 pays for reasoning that didn't help.

![Token efficiency vs F1](report_assets/token_efficiency.svg)

Source data: [Output token efficiency](#output-token-efficiency) table

### Cost split (input vs output)

Stacked horizontal bars per model: blue is the input share of per-episode cost and orange is the output share. Totals are labeled at the right, sorted ascending. Every model reads the same transcripts, so a long blue bar is an expensive input price and a long orange bar is a talkative model. Reasoning models are mostly orange.

![Cost split per model](report_assets/cost_split.svg)

Source data: [Cost breakdown (input vs output)](#cost-breakdown-input-vs-output) table

### Trial variance (determinism check)

Horizontal bars of mean F1 stdev across episodes per model. All trials run at temperature 0.0 so well-behaved models cluster near zero. Bars are green below 0.02 (effectively deterministic), yellow from 0.02 to 0.05 (slight noise), and red above 0.05 (single-trial F1 numbers for the model are suspect). Dotted lines mark the 0.02 and 0.05 thresholds.

![Trial F1 variance per model](report_assets/trial_variance.svg)

Source data: [Trial variance (determinism check)](#trial-variance-determinism-check) table

### Detection rate by ad length

Heatmap of model (row) vs ad-length bucket (column); each cell is the detection rate with sample size. Greener caught more ads in that bucket, redder missed more. Models are sorted by overall detection rate, strongest on top. Empty (gray) cells mean the bucket had no truth ads for that model's trials.

![Detection rate by ad length](report_assets/detection_by_length.svg)

Source data: [Detection rate by ad characteristic > By ad length](#by-ad-length) table

### Detection rate by ad position

Same layout as the ad-length heatmap, with columns for episode position (pre-roll, mid-roll, post-roll). Pre-roll is easy because of clear show-intro transitions. Post-roll is harder because models near the end of long episodes often produce shorter responses or run out of context to anchor on.

![Detection rate by ad position](report_assets/detection_by_position.svg)

Source data: [Detection rate by ad characteristic > By ad position](#by-ad-position) table

### Parser stress (extraction-method usage)

Heatmap of model (row) vs extraction method (column); each cell is the number of responses parsed that way. Columns are ordered by total usage. `json_array_direct` is the clean path; everything else is a recovery path taken because the model added markdown fences, wrapped the array in an object, or returned malformed JSON. Models near the top use the clean path most often and are easier to consume operationally.

![Parser stress heatmap](report_assets/parser_stress.svg)

Source data: [Parser stress test](#parser-stress-test) table


## Failures and provider issues

No unresolved call errors. Every (model, episode, trial, window) tuple ended with a parseable response.


## Precision, recall, and FP/FN breakdown

F1 collapses two failure modes into one number. A precision-leaning model misses ads but rarely flags non-ads. A recall-leaning model catches everything at the cost of false positives.

### Column key

| Column | Meaning | Range |
|---|---|---|
| **TP** (true positive) | Predicted an ad and a real ad existed at that span (IoU >= 0.5) | 0 to total truth ads |
| **FP** (false positive) | Predicted an ad where no real ad existed | 0 to total predictions |
| **FN** (false negative) | Missed a real ad entirely (no prediction matched it at IoU >= 0.5) | 0 to total truth ads |
| **Precision** | `TP / (TP + FP)`. Of the ads the model claimed, how many were real? Higher means fewer false positives. | 0.000 to 1.000 |
| **Recall** | `TP / (TP + FN)`. Of the real ads, how many did the model find? Higher means fewer misses. | 0.000 to 1.000 |

High precision with low recall means the model is cautious: it rarely flags a non-ad but misses real ads. High recall with low precision is the opposite: it catches everything but invents false positives. F1 is the harmonic mean of the two.

| Model | Precision | Recall | TP | FP | FN |
|---|---:|---:|---:|---:|---:|
| `claude-opus-5-6` | 0.917 | 0.967 | 313 | 29 | 12 |
| `google/gemini-4-neon` | 0.879 | 0.939 | 306 | 43 | 19 |
| `nvidia/nemotron-3.5-super-vl` | 0.893 | 0.911 | 292 | 48 | 33 |
| `anthropic/claude-sonnet-5.6` | 0.882 | 0.923 | 301 | 39 | 24 |
| `claude-fable-5-2` | 0.874 | 0.929 | 302 | 44 | 23 |
| `claude-haiku-4-5-20251001` | 0.855 | 0.950 | 305 | 65 | 20 |
| `meta/muse-spark-1.3` | 0.872 | 0.906 | 295 | 46 | 30 |
| `google/gemini-helium` | 0.859 | 0.890 | 293 | 52 | 32 |
| `google/gemini-3.8-flash` | 0.852 | 0.891 | 292 | 54 | 33 |
| `anthropic/claude-haiku-5.5` | 0.826 | 0.934 | 305 | 72 | 20 |
| `openai/gpt-6.3-astra` | 0.816 | 0.933 | 305 | 80 | 20 |
| `qwen/qwen4-35b-a3b` | 0.833 | 0.916 | 298 | 60 | 27 |
| `qwen/qwen4-max` | 0.823 | 0.924 | 302 | 76 | 23 |
| `meta/muse-ember-1.1` | 0.823 | 0.919 | 303 | 76 | 22 |
| `mistralai/mistral-large-4-0` | 0.829 | 0.905 | 294 | 68 | 31 |
| `google/gemini-3.5-flash-lite` | 0.831 | 0.916 | 295 | 74 | 30 |
| `openai/gpt-6-luna` | 0.813 | 0.930 | 304 | 85 | 21 |
| `openai/gpt-6.2-sol` | 0.817 | 0.919 | 300 | 75 | 25 |
| `google/gemma-4-31b-it` | 0.810 | 0.904 | 304 | 78 | 21 |
| `z-ai/glm-5.4` | 0.800 | 0.921 | 300 | 86 | 25 |
| `openai/gpt-6.1-terra` | 0.801 | 0.899 | 293 | 82 | 32 |
| `mistralai/mistral-5-flash` | 0.791 | 0.903 | 297 | 89 | 28 |
| `deepseek/deepseek-v4-pro-0813` | 0.790 | 0.906 | 298 | 85 | 27 |
| `x-ai/grok-4.7` | 0.788 | 0.892 | 292 | 84 | 33 |
| `z-ai/glm-5.3-flash` | 0.815 | 0.873 | 285 | 75 | 40 |
| `thinkingmachines/inkling-2-small` | 0.760 | 0.912 | 295 | 115 | 30 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.738 | 0.936 | 306 | 122 | 19 |
| `qwen/qwen3.8-flash` | 0.754 | 0.910 | 294 | 116 | 31 |
| `thinkingmachines/inkling-2-mini` | 0.774 | 0.813 | 265 | 86 | 60 |
| `google/gemma-4-26b-a4b-it` | 0.678 | 0.922 | 298 | 161 | 27 |
| `jev-latest (decision)` | 0.849 | 0.678 | 219 | 31 | 106 |
| `google/gemini-decision-2 (decision)` | 0.826 | 0.672 | 215 | 35 | 110 |
| `openai/gpt-6-luna-decisions (decision)` | 0.773 | 0.703 | 220 | 80 | 105 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.770 | 0.685 | 215 | 65 | 110 |
| `liquid/d1.3 (decision)` | 0.789 | 0.648 | 205 | 55 | 120 |
| `cloudflare/clef-2 (decision)` | 0.777 | 0.649 | 204 | 62 | 121 |
| `baseten/bison-1 (decision)` | 0.745 | 0.665 | 210 | 60 | 115 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.647 | 0.458 | 140 | 50 | 185 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.549 | 0.381 | 112 | 76 | 213 |

## Boundary accuracy

For ads that match the truth at IoU >= 0.5, how far off were the predicted start and end timestamps? Lower is better. A model can hit F1 cleanly while still being 20s off on every boundary, which hurts any pipeline that cuts the audio.

MAE is the size of the miss; bias is its direction (mean of predicted minus truth). A negative start bias or positive end bias means the cut extends past the ad and eats surrounding content. The opposite signs leave ad audio in. MinusPod cuts what the model flags, so outward bias over-cuts even when MAE looks acceptable. Near-zero bias with a large MAE means random misses.

| Model | Start MAE (s) | End MAE (s) | Start bias (s) | End bias (s) |
|---|---:|---:|---:|---:|
| `google/gemini-4-neon` | 2.89 | 1.60 | -0.47 | +0.82 |
| `anthropic/claude-sonnet-5.6` | 3.25 | 1.62 | -0.38 | +0.62 |
| `baseten/bison-1 (decision)` | 4.58 | 0.57 | -0.54 | +0.54 |
| `claude-fable-5-2` | 3.77 | 1.49 | -1.32 | +0.71 |
| `openai/gpt-6-luna-decisions (decision)` | 1.90 | 3.69 | +1.33 | -2.88 |
| `google/gemini-decision-2 (decision)` | 2.29 | 3.67 | +0.92 | -1.07 |
| `perplexity/pplx-decider-v1.2 (decision)` | 5.05 | 1.36 | +2.85 | +1.32 |
| `qwen/qwen4-max` | 4.62 | 2.10 | -0.87 | -0.58 |
| `z-ai/glm-5.4` | 4.36 | 2.37 | -0.73 | -1.22 |
| `microsoft/microsoft-decision-1.1 (decision)` | 5.21 | 1.54 | -1.74 | -1.00 |
| `google/gemini-helium` | 4.30 | 2.47 | -1.85 | -0.82 |
| `deepseek/deepseek-v4-pro-0813` | 4.47 | 2.56 | -0.97 | -1.76 |
| `deepseek/deepseek-v4.1-flash-1214` | 4.77 | 2.53 | -2.92 | -1.55 |
| `liquid/d1.3 (decision)` | 4.14 | 3.19 | +1.61 | -1.53 |
| `thinkingmachines/inkling-2-small` | 4.58 | 2.76 | -0.76 | +0.10 |
| `google/gemini-3.8-flash` | 5.08 | 2.46 | -2.39 | -1.10 |
| `claude-opus-5-6` | 6.01 | 1.58 | -3.39 | +1.39 |
| `qwen/qwen4-35b-a3b` | 5.82 | 1.88 | +2.48 | -0.16 |
| `mistralai/mistral-5-flash` | 5.41 | 2.30 | +0.10 | -0.72 |
| `meta/muse-ember-1.1` | 5.82 | 1.98 | -4.09 | -0.62 |
| `jev-latest (decision)` | 4.43 | 3.63 | +0.88 | -3.21 |
| `cloudflare/clef-2 (decision)` | 3.37 | 4.77 | +1.62 | -3.75 |
| `mistralai/mistral-large-4-0` | 5.76 | 2.54 | +1.33 | -1.63 |
| `x-ai/grok-4.7` | 5.69 | 2.64 | -2.96 | -1.44 |
| `nvidia/nemotron-3.5-super-vl` | 5.75 | 2.60 | -1.24 | -1.53 |
| `qwen/qwen3.8-flash` | 6.01 | 2.66 | -0.04 | -1.75 |
| `openai/gpt-6.3-astra` | 6.34 | 2.59 | -5.19 | -0.31 |
| `meta/muse-spark-1.3` | 6.45 | 2.48 | -3.51 | -1.48 |
| `openai/gpt-6.1-terra` | 6.30 | 2.73 | -6.28 | -0.62 |
| `openai/gpt-6.2-sol` | 6.23 | 2.99 | -5.07 | -0.66 |
| `google/gemini-3.5-flash-lite` | 6.49 | 2.82 | +4.02 | -1.56 |
| `anthropic/claude-haiku-5.5` | 7.46 | 1.99 | +2.56 | -0.31 |
| `google/gemma-4-31b-it` | 5.88 | 3.68 | -1.55 | -0.17 |
| `thinkingmachines/inkling-2-mini` | 6.27 | 3.33 | +1.99 | -0.82 |
| `openai/gpt-6-luna` | 7.23 | 2.65 | -5.36 | -1.33 |
| `z-ai/glm-5.3-flash` | 7.72 | 2.78 | -2.59 | -1.58 |
| `claude-haiku-4-5-20251001` | 8.21 | 2.84 | +3.09 | -1.70 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 3.06 | 8.02 | +0.72 | -7.29 |
| `google/gemma-4-26b-a4b-it` | 4.90 | 9.69 | +1.62 | -8.14 |

## Confidence calibration

Models report a `confidence` on each detected ad. A well-calibrated model is right ~95% of the time when it claims 0.95. The table bins each model's predictions and shows the actual hit rate (true positives at IoU >= 0.5). A bin near 1.0 is well-calibrated; a low rate on a high count means the model is overconfident.

| Model | 0.00-0.70 | 0.70-0.90 | 0.90-0.95 | 0.95-0.99 | 0.99+ | total |
|---|---:|---:|---:|---:|---:|---:|
| `anthropic/claude-haiku-5.5` | 0.16 (n=31) | 0.04 (n=27) | 0.86 (n=59) | 0.95 (n=260) | -- | 377 |
| `anthropic/claude-sonnet-5.6` | 0.00 (n=6) | 0.00 (n=14) | 0.10 (n=10) | 0.97 (n=166) | 0.97 (n=144) | 340 |
| `baseten/bison-1 (decision)` | -- | -- | -- | 0.17 (n=12) | 0.81 (n=258) | 270 |
| `claude-fable-5-2` | 0.00 (n=16) | 0.07 (n=14) | 0.14 (n=7) | 0.97 (n=308) | 0.00 (n=1) | 346 |
| `claude-haiku-4-5-20251001` | -- | 0.00 (n=10) | 0.54 (n=65) | 0.92 (n=295) | -- | 370 |
| `claude-opus-5-6` | 0.40 (n=10) | 0.29 (n=17) | 0.00 (n=5) | 0.98 (n=302) | 1.00 (n=8) | 342 |
| `cloudflare/clef-2 (decision)` | -- | -- | -- | 0.72 (n=152) | 0.83 (n=114) | 266 |
| `deepseek/deepseek-v4-pro-0813` | 0.00 (n=2) | 0.04 (n=23) | 0.18 (n=11) | 0.83 (n=283) | 0.92 (n=66) | 385 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.07 (n=44) | 0.15 (n=33) | 0.21 (n=19) | 0.87 (n=247) | 0.94 (n=85) | 428 |
| `google/gemini-3.5-flash-lite` | -- | 0.00 (n=1) | 0.00 (n=2) | 0.79 (n=316) | 0.92 (n=50) | 369 |
| `google/gemini-3.8-flash` | -- | 0.00 (n=13) | 0.00 (n=2) | 0.79 (n=153) | 0.96 (n=178) | 346 |
| `google/gemini-4-neon` | -- | 0.26 (n=19) | 0.00 (n=11) | 0.92 (n=108) | 0.96 (n=211) | 349 |
| `google/gemini-decision-2 (decision)` | -- | -- | -- | 0.67 (n=15) | 0.87 (n=235) | 250 |
| `google/gemini-helium` | -- | 0.00 (n=16) | 0.13 (n=15) | 0.87 (n=118) | 0.96 (n=196) | 345 |
| `google/gemma-4-26b-a4b-it` | 0.00 (n=1) | 0.00 (n=22) | 0.07 (n=57) | 0.74 (n=241) | 0.81 (n=143) | 464 |
| `google/gemma-4-31b-it` | -- | 0.00 (n=3) | 0.19 (n=26) | 0.72 (n=145) | 0.91 (n=213) | 387 |
| `jev-latest (decision)` | -- | -- | -- | 0.87 (n=236) | 0.93 (n=14) | 250 |
| `liquid/d1.3 (decision)` | -- | -- | -- | 0.70 (n=50) | 0.81 (n=210) | 260 |
| `meta/muse-ember-1.1` | 0.00 (n=2) | 0.09 (n=44) | 0.00 (n=10) | 0.94 (n=311) | 0.58 (n=12) | 379 |
| `meta/muse-spark-1.3` | -- | 0.00 (n=5) | 0.00 (n=11) | 0.91 (n=325) | -- | 341 |
| `microsoft/microsoft-decision-1.1 (decision)` | -- | -- | -- | 0.74 (n=190) | -- | 190 |
| `mistralai/mistral-5-flash` | 0.00 (n=2) | 0.12 (n=24) | 0.00 (n=11) | 0.28 (n=32) | 0.90 (n=317) | 386 |
| `mistralai/mistral-large-4-0` | -- | 0.00 (n=10) | 0.00 (n=11) | 0.85 (n=276) | 0.91 (n=65) | 362 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | -- | 0.00 (n=4) | 0.17 (n=6) | 0.62 (n=178) | -- | 188 |
| `nvidia/nemotron-3.5-super-vl` | 0.00 (n=1) | 0.00 (n=6) | 0.45 (n=11) | 0.89 (n=318) | 1.00 (n=4) | 340 |
| `openai/gpt-6-luna` | 0.00 (n=6) | 0.11 (n=38) | 0.38 (n=13) | 0.84 (n=90) | 0.90 (n=242) | 389 |
| `openai/gpt-6-luna-decisions (decision)` | -- | -- | -- | 0.00 (n=5) | 0.75 (n=295) | 300 |
| `openai/gpt-6.1-terra` | 0.00 (n=1) | 0.03 (n=30) | 0.00 (n=14) | 0.44 (n=16) | 0.90 (n=315) | 376 |
| `openai/gpt-6.2-sol` | -- | 0.00 (n=9) | 0.00 (n=11) | 0.26 (n=27) | 0.89 (n=328) | 375 |
| `openai/gpt-6.3-astra` | -- | 0.21 (n=19) | 0.10 (n=10) | 0.19 (n=26) | 0.88 (n=335) | 390 |
| `perplexity/pplx-decider-v1.2 (decision)` | -- | -- | -- | 0.50 (n=20) | 0.79 (n=260) | 280 |
| `qwen/qwen3.8-flash` | 0.00 (n=21) | 0.08 (n=48) | 0.36 (n=11) | 0.85 (n=308) | 0.93 (n=27) | 415 |
| `qwen/qwen4-35b-a3b` | 0.00 (n=15) | 0.00 (n=19) | 0.56 (n=16) | 0.94 (n=295) | 0.92 (n=13) | 358 |
| `qwen/qwen4-max` | 0.06 (n=35) | 0.05 (n=22) | 0.12 (n=8) | 0.95 (n=313) | -- | 378 |
| `thinkingmachines/inkling-2-mini` | 0.00 (n=4) | 0.04 (n=24) | 0.30 (n=40) | 0.89 (n=283) | -- | 351 |
| `thinkingmachines/inkling-2-small` | 0.08 (n=26) | 0.02 (n=44) | 0.39 (n=46) | 0.93 (n=294) | -- | 410 |
| `x-ai/grok-4.7` | 0.00 (n=2) | 0.00 (n=25) | 0.40 (n=35) | 0.89 (n=309) | 0.33 (n=6) | 377 |
| `z-ai/glm-5.3-flash` | 0.00 (n=17) | 0.00 (n=26) | 0.40 (n=15) | 0.92 (n=297) | 1.00 (n=6) | 361 |
| `z-ai/glm-5.4` | 0.00 (n=19) | 0.00 (n=29) | 0.00 (n=10) | 0.91 (n=319) | 1.00 (n=9) | 386 |

See `report_assets/calibration.svg` for the reliability diagram.

## Latency tail

Median latency hides outliers. p99 and max determine queue depth and worst-case wait. For OpenRouter-routed models the tail also reflects upstream provider load, not just model compute.

| Model | p50 | p90 | p95 | p99 | max |
|---|---:|---:|---:|---:|---:|
| `jev-latest (decision)` | 0.46s | 0.61s | 0.66s | 0.75s | 0.97s |
| `claude-haiku-4-5-20251001` | 0.49s | 3.70s | 4.62s | 7.16s | 185.70s |
| `google/gemma-4-26b-a4b-it` | 0.58s | 1.52s | 1.88s | 2.77s | 26.39s |
| `google/gemma-4-31b-it` | 0.86s | 1.92s | 2.37s | 3.74s | 7.02s |
| `google/gemini-3.5-flash-lite` | 0.88s | 1.36s | 1.50s | 1.86s | 2.31s |
| `claude-opus-5-6` | 1.04s | 2.43s | 3.09s | 5.54s | 182.34s |
| `openai/gpt-6.2-sol` | 1.37s | 3.55s | 4.45s | 6.28s | 9.48s |
| `qwen/qwen4-35b-a3b` | 1.41s | 6.23s | 9.38s | 19.31s | 46.46s |
| `microsoft/microsoft-decision-1.1 (decision)` | 1.58s | 2.25s | 2.36s | 2.56s | 2.68s |
| `deepseek/deepseek-v4.1-flash-1214` | 1.68s | 9.61s | 12.86s | 25.85s | 55.03s |
| `openai/gpt-6-luna-decisions (decision)` | 1.71s | 2.22s | 2.40s | 2.81s | 3.23s |
| `claude-fable-5-2` | 1.81s | 7.77s | 9.09s | 12.93s | 181.97s |
| `google/gemini-decision-2 (decision)` | 2.02s | 2.69s | 2.85s | 3.52s | 5.01s |
| `anthropic/claude-haiku-5.5` | 2.19s | 5.15s | 6.07s | 8.45s | 10.37s |
| `openai/gpt-6.3-astra` | 2.21s | 3.69s | 4.14s | 5.86s | 9.16s |
| `cloudflare/clef-2 (decision)` | 2.29s | 3.09s | 3.31s | 8.37s | 18.51s |
| `openai/gpt-6.1-terra` | 2.43s | 6.41s | 9.49s | 23.53s | 75.82s |
| `anthropic/claude-sonnet-5.6` | 2.45s | 4.84s | 6.07s | 7.58s | 9.96s |
| `mistralai/mistral-5-flash` | 2.57s | 17.36s | 22.43s | 50.77s | 80.96s |
| `liquid/d1.3 (decision)` | 2.65s | 4.27s | 4.85s | 6.06s | 10.91s |
| `deepseek/deepseek-v4-pro-0813` | 2.73s | 39.28s | 82.53s | 146.37s | 243.79s |
| `perplexity/pplx-decider-v1.2 (decision)` | 2.96s | 4.73s | 5.48s | 7.13s | 12.13s |
| `qwen/qwen4-max` | 3.33s | 13.49s | 17.53s | 27.41s | 59.17s |
| `openai/gpt-6-luna` | 3.45s | 10.10s | 12.39s | 16.77s | 25.07s |
| `z-ai/glm-5.4` | 3.45s | 11.99s | 17.33s | 35.14s | 79.12s |
| `meta/muse-ember-1.1` | 3.49s | 11.68s | 15.11s | 27.57s | 43.69s |
| `thinkingmachines/inkling-2-small` | 4.00s | 18.51s | 27.66s | 43.71s | 83.31s |
| `nvidia/nemotron-3.5-super-vl` | 4.28s | 14.83s | 20.02s | 35.44s | 54.60s |
| `z-ai/glm-5.3-flash` | 4.33s | 20.12s | 34.13s | 80.37s | 188.66s |
| `meta/muse-spark-1.3` | 6.36s | 17.81s | 25.32s | 39.31s | 82.43s |
| `google/gemini-helium` | 6.59s | 15.71s | 19.30s | 23.98s | 26.61s |
| `google/gemini-3.8-flash` | 7.12s | 21.11s | 27.24s | 31.69s | 37.95s |
| `thinkingmachines/inkling-2-mini` | 7.36s | 34.97s | 59.14s | 81.83s | 127.73s |
| `google/gemini-4-neon` | 10.11s | 29.53s | 36.23s | 59.94s | 102.99s |
| `baseten/bison-1 (decision)` | 10.22s | 18.46s | 22.32s | 28.75s | 36.33s |
| `mistralai/mistral-large-4-0` | 11.90s | 55.63s | 67.88s | 95.09s | 120.04s |
| `qwen/qwen3.8-flash` | 16.25s | 63.11s | 92.61s | 160.88s | 217.41s |
| `x-ai/grok-4.7` | 19.39s | 119.25s | 156.91s | 224.50s | 403.34s |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 25.57s | 52.24s | 53.81s | 58.88s | 406.62s |

## Output token efficiency

Output tokens spent per detected ad. Lower is more concise: the model finds an ad and returns the JSON. Higher means text the parser discards, which costs money whether or not the answer is right. Cost / TP is the cost of one pass over the corpus divided by the true positives found in that pass.

| Model | Total output tokens | Ads detected | Tokens / ad | Cost / TP |
|---|---:|---:|---:|---:|
| `google/gemma-4-26b-a4b-it` | 97,630 | 1335 | 73 | $0.0017 |
| `google/gemma-4-31b-it` | 93,015 | 1233 | 75 | $0.0051 |
| `google/gemini-3.5-flash-lite` | 86,074 | 1136 | 76 | $0.0083 |
| `claude-haiku-4-5-20251001` | 127,800 | 1210 | 106 | $0.0289 |
| `openai/gpt-6.3-astra` | 66,211 | 602 | 110 | $0.1901 |
| `perplexity/pplx-decider-v1.2 (decision)` | 45,345 | 370 | 123 | $0.0010 |
| `baseten/bison-1 (decision)` | 45,330 | 355 | 128 | $0.0058 |
| `openai/gpt-6.2-sol` | 74,521 | 565 | 132 | $0.0486 |
| `claude-opus-5-6` | 95,568 | 577 | 166 | $0.1481 |
| `microsoft/microsoft-decision-1.1 (decision)` | 45,155 | 235 | 192 | $0.0029 |
| `openai/gpt-6.1-terra` | 147,711 | 569 | 260 | $0.0261 |
| `claude-fable-5-2` | 301,049 | 599 | 503 | $0.3342 |
| `anthropic/claude-sonnet-5.6` | 277,786 | 531 | 523 | $0.0821 |
| `openai/gpt-6-luna` | 425,241 | 612 | 695 | $0.0030 |
| `qwen/qwen4-max` | 463,324 | 612 | 757 | $0.0421 |
| `qwen/qwen4-35b-a3b` | 569,638 | 675 | 844 | $0.0008 |
| `anthropic/claude-haiku-5.5` | 538,248 | 616 | 874 | $0.0045 |
| `deepseek/deepseek-v4.1-flash-1214` | 855,757 | 705 | 1214 | $0.0052 |
| `deepseek/deepseek-v4-pro-0813` | 1,481,839 | 882 | 1680 | $0.0260 |
| `mistralai/mistral-5-flash` | 1,233,950 | 610 | 2023 | $0.0030 |
| `z-ai/glm-5.4` | 1,600,496 | 655 | 2444 | $0.0570 |
| `jev-latest (decision)` | 841,436 | 334 | 2519 | $0.0020 |
| `google/gemini-helium` | 1,424,342 | 564 | 2525 | $0.0751 |
| `google/gemini-3.8-flash` | 1,429,578 | 531 | 2692 | $0.0413 |
| `google/gemini-4-neon` | 1,579,150 | 573 | 2756 | $0.1515 |
| `z-ai/glm-5.3-flash` | 1,950,130 | 609 | 3202 | $0.0069 |
| `meta/muse-spark-1.3` | 1,751,892 | 538 | 3256 | $0.0549 |
| `meta/muse-ember-1.1` | 2,619,164 | 630 | 4157 | $0.0046 |
| `mistralai/mistral-large-4-0` | 3,332,513 | 785 | 4245 | $0.0412 |
| `qwen/qwen3.8-flash` | 2,738,619 | 630 | 4347 | $0.0082 |
| `thinkingmachines/inkling-2-small` | 3,109,390 | 686 | 4533 | $0.0093 |
| `nvidia/nemotron-3.5-super-vl` | 3,497,754 | 726 | 4818 | $0.0096 |
| `thinkingmachines/inkling-2-mini` | 4,118,317 | 638 | 6455 | $0.0023 |
| `x-ai/grok-4.7` | 4,101,834 | 613 | 6691 | $0.1418 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 9,736,889 | 365 | 26676 | $0.0104 |
| `cloudflare/clef-2 (decision)` | 0 | 352 | 0 | $0.0179 |
| `google/gemini-decision-2 (decision)` | 0 | 340 | 0 | $0.0053 |
| `liquid/d1.3 (decision)` | 0 | 350 | 0 | $0.0011 |
| `openai/gpt-6-luna-decisions (decision)` | 0 | 410 | 0 | $0.0073 |

## Cost breakdown (input vs output)

Where each model's per-episode dollars go, at the same pricing snapshot as every other table. Every model reads the same transcripts, so input cost varies only with the provider's input price. Output cost varies with how much the model writes. A high output share on a modest total usually means reasoning tokens, and a cheap per-token model can still land mid-table by writing thousands of them. Failed calls are excluded, as in the cost column elsewhere.

| Model | Cost / episode | Input | Output | Output share |
|---|---:|---:|---:|---:|
| `claude-fable-5-2` | $1.0624 | $0.9356 | $0.1268 | 12% |
| `openai/gpt-6.3-astra` | $0.6104 | $0.5825 | $0.0279 | 5% |
| `google/gemini-4-neon` | $0.4879 | $0.2386 | $0.2493 | 51% |
| `claude-opus-5-6` | $0.4879 | $0.4678 | $0.0201 | 4% |
| `x-ai/grok-4.7` | $0.4359 | $0.1769 | $0.2591 | 59% |
| `anthropic/claude-sonnet-5.6` | $0.2601 | $0.2308 | $0.0292 | 11% |
| `google/gemini-helium` | $0.2317 | $0.1193 | $0.1124 | 49% |
| `z-ai/glm-5.4` | $0.1799 | $0.1057 | $0.0741 | 41% |
| `meta/muse-spark-1.3` | $0.1705 | $0.0921 | $0.0784 | 46% |
| `openai/gpt-6.2-sol` | $0.1535 | $0.1456 | $0.0078 | 5% |
| `qwen/qwen4-max` | $0.1337 | $0.1129 | $0.0208 | 16% |
| `mistralai/mistral-large-4-0` | $0.1274 | $0.0537 | $0.0737 | 58% |
| `google/gemini-3.8-flash` | $0.1270 | $0.0649 | $0.0621 | 49% |
| `claude-haiku-4-5-20251001` | $0.0928 | $0.0861 | $0.0067 | 7% |
| `deepseek/deepseek-v4-pro-0813` | $0.0815 | $0.0506 | $0.0309 | 38% |
| `openai/gpt-6.1-terra` | $0.0806 | $0.0728 | $0.0078 | 10% |
| `nvidia/nemotron-3.5-super-vl` | $0.0294 | $0.0121 | $0.0173 | 59% |
| `thinkingmachines/inkling-2-small` | $0.0289 | $0.0125 | $0.0164 | 57% |
| `google/gemini-3.5-flash-lite` | $0.0259 | $0.0236 | $0.0023 | 9% |
| `qwen/qwen3.8-flash` | $0.0255 | $0.0119 | $0.0135 | 53% |
| `z-ai/glm-5.3-flash` | $0.0206 | $0.0083 | $0.0123 | 60% |
| `deepseek/deepseek-v4.1-flash-1214` | $0.0169 | $0.0115 | $0.0054 | 32% |
| `google/gemma-4-31b-it` | $0.0162 | $0.0158 | $0.0004 | 2% |
| `meta/muse-ember-1.1` | $0.0148 | $0.0051 | $0.0096 | 65% |
| `anthropic/claude-haiku-5.5` | $0.0144 | $0.0115 | $0.0028 | 20% |
| `nvidia/nemotron-3.5-lightning (free variant available)` | $0.0123 | $0.0020 | $0.0102 | 84% |
| `openai/gpt-6-luna` | $0.0095 | $0.0073 | $0.0022 | 24% |
| `mistralai/mistral-5-flash` | $0.0095 | $0.0064 | $0.0031 | 33% |
| `thinkingmachines/inkling-2-mini` | $0.0064 | $0.0021 | $0.0043 | 67% |
| `google/gemma-4-26b-a4b-it` | $0.0052 | $0.0050 | $0.0002 | 4% |
| `jev-latest (decision)` | $0.0047 | $0.0047 | $0.0000 | 0% |
| `qwen/qwen4-35b-a3b` | $0.0025 | $0.0016 | $0.0009 | 36% |

## Trial variance (determinism check)

All trials run at temperature 0.0, so a stable model should show F1 stdev near zero across trials. Higher numbers mean the model is non-deterministic even at temp=0, and a single trial's number can't be trusted.

| Model | Mean F1 stdev across episodes | Highest single-episode stdev |
|---|---:|---:|
| `claude-opus-5-6` | 0.0130 | 0.0894 |
| `google/gemini-4-neon` | 0.0161 | 0.2236 |
| `nvidia/nemotron-3.5-super-vl` | 0.0644 | 0.2236 |
| `anthropic/claude-sonnet-5.6` | 0.0077 | 0.0820 |
| `claude-fable-5-2` | 0.0216 | 0.2236 |
| `claude-haiku-4-5-20251001` | 0.0000 | 0.0000 |
| `meta/muse-spark-1.3` | 0.0015 | 0.0263 |
| `google/gemini-helium` | 0.0389 | 0.2739 |
| `google/gemini-3.8-flash` | 0.0305 | 0.2981 |
| `anthropic/claude-haiku-5.5` | 0.0241 | 0.1491 |
| `openai/gpt-6.3-astra` | 0.0000 | 0.0000 |
| `qwen/qwen4-35b-a3b` | 0.0386 | 0.1071 |
| `qwen/qwen4-max` | 0.0292 | 0.1196 |
| `meta/muse-ember-1.1` | 0.0306 | 0.1789 |
| `mistralai/mistral-large-4-0` | 0.0199 | 0.2173 |
| `google/gemini-3.5-flash-lite` | 0.0593 | 0.3194 |
| `openai/gpt-6-luna` | 0.0316 | 0.1697 |
| `openai/gpt-6.2-sol` | 0.0254 | 0.1536 |
| `google/gemma-4-31b-it` | 0.0257 | 0.2022 |
| `z-ai/glm-5.4` | 0.0132 | 0.0609 |
| `openai/gpt-6.1-terra` | 0.0339 | 0.1789 |
| `mistralai/mistral-5-flash` | 0.0405 | 0.1921 |
| `deepseek/deepseek-v4-pro-0813` | 0.0671 | 0.1946 |
| `x-ai/grok-4.7` | 0.0381 | 0.2074 |
| `z-ai/glm-5.3-flash` | 0.0779 | 0.2042 |
| `thinkingmachines/inkling-2-small` | 0.0503 | 0.1732 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.0331 | 0.1536 |
| `qwen/qwen3.8-flash` | 0.0396 | 0.1536 |
| `thinkingmachines/inkling-2-mini` | 0.0955 | 0.2724 |
| `google/gemma-4-26b-a4b-it` | 0.0803 | 0.2236 |
| `jev-latest (decision)` | 0.0355 | 0.1565 |
| `google/gemini-decision-2 (decision)` | 0.0000 | 0.0000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.0000 | 0.0000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.0000 | 0.0000 |
| `liquid/d1.3 (decision)` | 0.0000 | 0.0000 |
| `cloudflare/clef-2 (decision)` | 0.0134 | 0.0934 |
| `baseten/bison-1 (decision)` | 0.0000 | 0.0000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.0000 | 0.0000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.1619 | 0.4714 |

## Cross-model agreement

For each of the 222 (episode, window, trial-equivalent) entries, how many of the 39 active models predicted at least one ad? High-agreement windows are clear ads or clear non-ads. Low-agreement windows are where models disagree and are candidates for ensemble voting.

| Models predicting an ad | Window count | Share |
|---:|---:|---:|
| 0 of 39 | 90 | 40.5% |
| 1 of 39 | 18 | 8.1% |
| 2 of 39 | 3 | 1.4% |
| 4 of 39 | 1 | 0.5% |
| 6 of 39 | 2 | 0.9% |
| 8 of 39 | 2 | 0.9% |
| 10 of 39 | 1 | 0.5% |
| 14 of 39 | 2 | 0.9% |
| 15 of 39 | 1 | 0.5% |
| 16 of 39 | 1 | 0.5% |
| 17 of 39 | 2 | 0.9% |
| 18 of 39 | 1 | 0.5% |
| 19 of 39 | 2 | 0.9% |
| 21 of 39 | 1 | 0.5% |
| 26 of 39 | 1 | 0.5% |
| 29 of 39 | 1 | 0.5% |
| 30 of 39 | 7 | 3.2% |
| 31 of 39 | 12 | 5.4% |
| 32 of 39 | 4 | 1.8% |
| 33 of 39 | 1 | 0.5% |
| 34 of 39 | 1 | 0.5% |
| 35 of 39 | 3 | 1.4% |
| 36 of 39 | 7 | 3.2% |
| 37 of 39 | 4 | 1.8% |
| 38 of 39 | 27 | 12.2% |
| 39 of 39 | 27 | 12.2% |

Rows near the top are windows where the field disagrees (most models said no, a few said yes, usually false positives). Rows near the bottom are windows where the field broadly agrees (typical of clear sponsor reads).

### Per-model alignment with consensus

Same data per model. The **majority** for a window is whether more than half of the 39 active models flagged an ad. Each model either voted with the majority or against it, giving four buckets:

- **with-yes**: this model voted yes, majority also voted yes (likely true positive)
- **with-no**: this model voted no, majority also voted no (likely true negative)
- **broke-yes**: this model voted yes, majority voted no (likely false positive / hallucination)
- **broke-no**: this model voted no, majority voted yes (likely missed real ad)

Alignment rate is `(with-yes + with-no) / total`. Low alignment means the model often disagrees with the consensus, which is brilliance or noise depending on whether those disagreements are where its F1 wins or loses.

| Model | with-yes | with-no | broke-yes | broke-no | Alignment |
|---|---:|---:|---:|---:|---:|
| `anthropic/claude-sonnet-5.6` | 95 | 126 | 0 | 1 | 99.5% |
| `claude-haiku-4-5-20251001` | 95 | 125 | 1 | 1 | 99.1% |
| `google/gemini-4-neon` | 95 | 125 | 1 | 1 | 99.1% |
| `openai/gpt-6.2-sol` | 95 | 124 | 2 | 1 | 98.6% |
| `claude-fable-5-2` | 95 | 123 | 3 | 1 | 98.2% |
| `claude-opus-5-6` | 95 | 123 | 3 | 1 | 98.2% |
| `google/gemini-helium` | 94 | 124 | 2 | 2 | 98.2% |
| `meta/muse-spark-1.3` | 93 | 125 | 1 | 3 | 98.2% |
| `mistralai/mistral-large-4-0` | 95 | 123 | 3 | 1 | 98.2% |
| `meta/muse-ember-1.1` | 96 | 121 | 5 | 0 | 97.7% |
| `nvidia/nemotron-3.5-super-vl` | 93 | 124 | 2 | 3 | 97.7% |
| `qwen/qwen4-35b-a3b` | 96 | 121 | 5 | 0 | 97.7% |
| `google/gemini-3.5-flash-lite` | 94 | 122 | 4 | 2 | 97.3% |
| `openai/gpt-6.1-terra` | 95 | 121 | 5 | 1 | 97.3% |
| `google/gemma-4-31b-it` | 96 | 119 | 7 | 0 | 96.8% |
| `mistralai/mistral-5-flash` | 96 | 119 | 7 | 0 | 96.8% |
| `openai/gpt-6-luna` | 96 | 119 | 7 | 0 | 96.8% |
| `openai/gpt-6.3-astra` | 95 | 120 | 6 | 1 | 96.8% |
| `z-ai/glm-5.4` | 96 | 119 | 7 | 0 | 96.8% |
| `thinkingmachines/inkling-2-mini` | 96 | 118 | 8 | 0 | 96.4% |
| `anthropic/claude-haiku-5.5` | 96 | 117 | 9 | 0 | 95.9% |
| `google/gemini-3.8-flash` | 94 | 119 | 7 | 2 | 95.9% |
| `deepseek/deepseek-v4-pro-0813` | 96 | 116 | 10 | 0 | 95.5% |
| `qwen/qwen4-max` | 95 | 117 | 9 | 1 | 95.5% |
| `thinkingmachines/inkling-2-small` | 96 | 116 | 10 | 0 | 95.5% |
| `x-ai/grok-4.7` | 96 | 116 | 10 | 0 | 95.5% |
| `z-ai/glm-5.3-flash` | 96 | 116 | 10 | 0 | 95.5% |
| `qwen/qwen3.8-flash` | 96 | 113 | 13 | 0 | 94.1% |
| `deepseek/deepseek-v4.1-flash-1214` | 96 | 112 | 14 | 0 | 93.7% |
| `openai/gpt-6-luna-decisions (decision)` | 74 | 126 | 0 | 22 | 90.1% |
| `perplexity/pplx-decider-v1.2 (decision)` | 69 | 126 | 0 | 27 | 87.8% |
| `jev-latest (decision)` | 67 | 126 | 0 | 29 | 86.9% |
| `cloudflare/clef-2 (decision)` | 66 | 126 | 0 | 30 | 86.5% |
| `google/gemma-4-26b-a4b-it` | 96 | 96 | 30 | 0 | 86.5% |
| `liquid/d1.3 (decision)` | 66 | 126 | 0 | 30 | 86.5% |
| `baseten/bison-1 (decision)` | 66 | 125 | 1 | 30 | 86.0% |
| `google/gemini-decision-2 (decision)` | 65 | 126 | 0 | 31 | 86.0% |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 62 | 115 | 11 | 34 | 79.7% |
| `microsoft/microsoft-decision-1.1 (decision)` | 44 | 124 | 2 | 52 | 75.7% |

### Windows flagged with no truth ad

The other side of the histogram: windows the ground truth marks ad-free, ranked by how many of the 39 models flagged them anyway (in at least one trial). A window near the top either resembles an ad, which precision-focused validator rules should train against, or is a spot the truth file missed. These are the first windows worth a manual re-listen, since on a corpus this size a single mislabeled window moves scores. No-ad control episodes are included and tagged.

| Episode | Window | Span | Models flagging |
|---|---:|---|---:|
| `ep-my-brother-my-brother-and-me-690c2661afc2` | 8 | 3360-3520s | 31 of 39 |
| `ep-my-brother-my-brother-and-me-690c2661afc2` | 7 | 2940-3520s | 30 of 39 |
| `ep-the-brilliant-idiots-0bb9bf634c8e` | 10 | 4200-4800s | 26 of 39 |
| `ep-my-brother-my-brother-and-me-690c2661afc2` | 6 | 2520-3120s | 21 of 39 |
| `ep-on-air-with-dan-and-alex2-574e4f303730` | 6 | 2520-3120s | 19 of 39 |
| `ep-on-air-with-dan-and-alex2-574e4f303730` | 5 | 2100-2700s | 18 of 39 |
| `ep-drink-champs-30c9a2d49f13` | 12 | 5040-5640s | 17 of 39 |
| `ep-the-brilliant-idiots-0bb9bf634c8e` | 9 | 3780-4380s | 17 of 39 |
| `ep-drink-champs-30c9a2d49f13` | 35 | 14700-15300s | 16 of 39 |
| `ep-crime-junkie-8ce498f299d7` | 1 | 420-1020s | 15 of 39 |
| `ep-daily-gist-chicago-70a82fe93a5c` | 2 | 840-1271s | 14 of 39 |
| `ep-daily-gist-chicago-70a82fe93a5c` | 3 | 1260-1271s | 14 of 39 |
| `ep-ai-cloud-essentials-e8dc897fbd6b` (no-ad control) | 0 | 0-600s | 8 of 39 |
| `ep-my-brother-my-brother-and-me-690c2661afc2` | 5 | 2100-2700s | 6 of 39 |
| `ep-on-air-with-dan-and-alex2-574e4f303730` | 2 | 840-1440s | 6 of 39 |

... and 4 more with 2+ votes.

## Detection rate by ad characteristic

Aggregate detection rates can hide blind spots. For each model, this is the fraction of truth ads in each bucket that were detected (matched at IoU >= 0.5).

### By ad length

Truth ads bucketed by duration: short (<30s), medium (30-90s), long (>=90s). Cells show the detection rate (fraction of truth ads in that bucket the model caught) with the sample size `n`, so a 1.00 on a 2-ad bucket isn't over-weighted.

| Model | long (>=90s) | medium (30-90s) | short (<30s) |
|---|---:|---:|---:|
| `anthropic/claude-haiku-5.5` | 0.95 (n=195) | 0.95 (n=105) | 0.80 (n=25) |
| `anthropic/claude-sonnet-5.6` | 0.95 (n=195) | 0.95 (n=105) | 0.60 (n=25) |
| `baseten/bison-1 (decision)` | 0.51 (n=195) | 0.90 (n=105) | 0.60 (n=25) |
| `claude-fable-5-2` | 0.95 (n=195) | 0.95 (n=105) | 0.64 (n=25) |
| `claude-haiku-4-5-20251001` | 0.95 (n=195) | 0.95 (n=105) | 0.80 (n=25) |
| `claude-opus-5-6` | 0.97 (n=195) | 0.99 (n=105) | 0.80 (n=25) |
| `cloudflare/clef-2 (decision)` | 0.48 (n=195) | 0.90 (n=105) | 0.60 (n=25) |
| `deepseek/deepseek-v4-pro-0813` | 0.93 (n=195) | 0.95 (n=105) | 0.64 (n=25) |
| `deepseek/deepseek-v4.1-flash-1214` | 0.93 (n=195) | 1.00 (n=105) | 0.80 (n=25) |
| `google/gemini-3.5-flash-lite` | 0.92 (n=195) | 0.90 (n=105) | 0.84 (n=25) |
| `google/gemini-3.8-flash` | 0.94 (n=195) | 0.89 (n=105) | 0.60 (n=25) |
| `google/gemini-4-neon` | 0.95 (n=195) | 1.00 (n=105) | 0.64 (n=25) |
| `google/gemini-decision-2 (decision)` | 0.54 (n=195) | 0.90 (n=105) | 0.60 (n=25) |
| `google/gemini-helium` | 0.91 (n=195) | 0.95 (n=105) | 0.60 (n=25) |
| `google/gemma-4-26b-a4b-it` | 0.92 (n=195) | 0.94 (n=105) | 0.80 (n=25) |
| `google/gemma-4-31b-it` | 0.94 (n=195) | 0.95 (n=105) | 0.80 (n=25) |
| `jev-latest (decision)` | 0.57 (n=195) | 0.88 (n=105) | 0.60 (n=25) |
| `liquid/d1.3 (decision)` | 0.49 (n=195) | 0.90 (n=105) | 0.60 (n=25) |
| `meta/muse-ember-1.1` | 0.94 (n=195) | 0.99 (n=105) | 0.60 (n=25) |
| `meta/muse-spark-1.3` | 0.92 (n=195) | 0.95 (n=105) | 0.60 (n=25) |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.38 (n=195) | 0.48 (n=105) | 0.60 (n=25) |
| `mistralai/mistral-5-flash` | 0.91 (n=195) | 0.99 (n=105) | 0.60 (n=25) |
| `mistralai/mistral-large-4-0` | 0.92 (n=195) | 0.95 (n=105) | 0.60 (n=25) |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.22 (n=195) | 0.52 (n=105) | 0.56 (n=25) |
| `nvidia/nemotron-3.5-super-vl` | 0.90 (n=195) | 0.92 (n=105) | 0.76 (n=25) |
| `openai/gpt-6-luna` | 0.93 (n=195) | 1.00 (n=105) | 0.68 (n=25) |
| `openai/gpt-6-luna-decisions (decision)` | 0.51 (n=195) | 0.95 (n=105) | 0.80 (n=25) |
| `openai/gpt-6.1-terra` | 0.91 (n=195) | 0.95 (n=105) | 0.60 (n=25) |
| `openai/gpt-6.2-sol` | 0.92 (n=195) | 1.00 (n=105) | 0.60 (n=25) |
| `openai/gpt-6.3-astra` | 0.92 (n=195) | 1.00 (n=105) | 0.80 (n=25) |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.51 (n=195) | 0.95 (n=105) | 0.60 (n=25) |
| `qwen/qwen3.8-flash` | 0.90 (n=195) | 0.96 (n=105) | 0.68 (n=25) |
| `qwen/qwen4-35b-a3b` | 0.94 (n=195) | 0.94 (n=105) | 0.60 (n=25) |
| `qwen/qwen4-max` | 0.95 (n=195) | 0.97 (n=105) | 0.60 (n=25) |
| `thinkingmachines/inkling-2-mini` | 0.82 (n=195) | 0.88 (n=105) | 0.56 (n=25) |
| `thinkingmachines/inkling-2-small` | 0.90 (n=195) | 0.97 (n=105) | 0.68 (n=25) |
| `x-ai/grok-4.7` | 0.91 (n=195) | 0.95 (n=105) | 0.60 (n=25) |
| `z-ai/glm-5.3-flash` | 0.90 (n=195) | 0.90 (n=105) | 0.60 (n=25) |
| `z-ai/glm-5.4` | 0.95 (n=195) | 0.95 (n=105) | 0.60 (n=25) |

### By ad position

Truth ads bucketed by where they fall in the episode: pre-roll (first 10%), mid-roll (10-90%), post-roll (last 10%). Cells use the same detection-rate-with-`n` format as ad length.

| Model | pre-roll (<10%) | mid-roll (10-90%) | post-roll (>90%) |
|---|---:|---:|---:|
| `anthropic/claude-haiku-5.5` | 1.00 (n=90) | 0.96 (n=165) | 0.80 (n=70) |
| `anthropic/claude-sonnet-5.6` | 1.00 (n=90) | 0.94 (n=165) | 0.80 (n=70) |
| `baseten/bison-1 (decision)` | 0.83 (n=90) | 0.52 (n=165) | 0.71 (n=70) |
| `claude-fable-5-2` | 1.00 (n=90) | 0.95 (n=165) | 0.80 (n=70) |
| `claude-haiku-4-5-20251001` | 1.00 (n=90) | 0.97 (n=165) | 0.79 (n=70) |
| `claude-opus-5-6` | 1.00 (n=90) | 0.97 (n=165) | 0.90 (n=70) |
| `cloudflare/clef-2 (decision)` | 0.87 (n=90) | 0.52 (n=165) | 0.59 (n=70) |
| `deepseek/deepseek-v4-pro-0813` | 1.00 (n=90) | 0.93 (n=165) | 0.79 (n=70) |
| `deepseek/deepseek-v4.1-flash-1214` | 1.00 (n=90) | 0.95 (n=165) | 0.86 (n=70) |
| `google/gemini-3.5-flash-lite` | 0.94 (n=90) | 0.95 (n=165) | 0.77 (n=70) |
| `google/gemini-3.8-flash` | 0.92 (n=90) | 0.93 (n=165) | 0.79 (n=70) |
| `google/gemini-4-neon` | 1.00 (n=90) | 0.95 (n=165) | 0.86 (n=70) |
| `google/gemini-decision-2 (decision)` | 0.89 (n=90) | 0.52 (n=165) | 0.71 (n=70) |
| `google/gemini-helium` | 1.00 (n=90) | 0.90 (n=165) | 0.77 (n=70) |
| `google/gemma-4-26b-a4b-it` | 0.97 (n=90) | 0.95 (n=165) | 0.77 (n=70) |
| `google/gemma-4-31b-it` | 1.00 (n=90) | 0.95 (n=165) | 0.81 (n=70) |
| `jev-latest (decision)` | 0.81 (n=90) | 0.56 (n=165) | 0.77 (n=70) |
| `liquid/d1.3 (decision)` | 0.83 (n=90) | 0.52 (n=165) | 0.64 (n=70) |
| `meta/muse-ember-1.1` | 1.00 (n=90) | 0.93 (n=165) | 0.84 (n=70) |
| `meta/muse-spark-1.3` | 1.00 (n=90) | 0.91 (n=165) | 0.79 (n=70) |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.56 (n=90) | 0.30 (n=165) | 0.57 (n=70) |
| `mistralai/mistral-5-flash` | 0.99 (n=90) | 0.90 (n=165) | 0.84 (n=70) |
| `mistralai/mistral-large-4-0` | 1.00 (n=90) | 0.90 (n=165) | 0.79 (n=70) |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.46 (n=90) | 0.30 (n=165) | 0.30 (n=70) |
| `nvidia/nemotron-3.5-super-vl` | 0.96 (n=90) | 0.92 (n=165) | 0.79 (n=70) |
| `openai/gpt-6-luna` | 1.00 (n=90) | 0.93 (n=165) | 0.86 (n=70) |
| `openai/gpt-6-luna-decisions (decision)` | 0.89 (n=90) | 0.58 (n=165) | 0.64 (n=70) |
| `openai/gpt-6.1-terra` | 0.99 (n=90) | 0.91 (n=165) | 0.77 (n=70) |
| `openai/gpt-6.2-sol` | 0.99 (n=90) | 0.92 (n=165) | 0.86 (n=70) |
| `openai/gpt-6.3-astra` | 1.00 (n=90) | 0.94 (n=165) | 0.86 (n=70) |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.89 (n=90) | 0.58 (n=165) | 0.57 (n=70) |
| `qwen/qwen3.8-flash` | 1.00 (n=90) | 0.90 (n=165) | 0.80 (n=70) |
| `qwen/qwen4-35b-a3b` | 1.00 (n=90) | 0.92 (n=165) | 0.81 (n=70) |
| `qwen/qwen4-max` | 0.99 (n=90) | 0.94 (n=165) | 0.83 (n=70) |
| `thinkingmachines/inkling-2-mini` | 0.87 (n=90) | 0.87 (n=165) | 0.61 (n=70) |
| `thinkingmachines/inkling-2-small` | 1.00 (n=90) | 0.90 (n=165) | 0.81 (n=70) |
| `x-ai/grok-4.7` | 0.98 (n=90) | 0.90 (n=165) | 0.79 (n=70) |
| `z-ai/glm-5.3-flash` | 0.99 (n=90) | 0.87 (n=165) | 0.74 (n=70) |
| `z-ai/glm-5.4` | 1.00 (n=90) | 0.94 (n=165) | 0.79 (n=70) |

## Quick Comparison

One row per model, one column per episode. The headline columns (`F1`, `Cost/ep`, `p50`) summarize all episodes. The per-episode columns show whether a model's average hides wide swings, such as a good overall score with a bad result on one genre. `F1 stdev` averages the per-trial standard deviations across episodes. High values mean the model isn't deterministic at temperature 0.0, so its single-trial F1 is noisy. `Moderation blocked` is the share of attempted calls the provider refused on content grounds. Those windows never reach scoring, so a non-zero value means that row's F1 covers a subset of the corpus and is not comparable to a row at `-`.

| Model | F1 | Cost/ep | p50 | ep-andy-and-ari-e774e8022fab | ep-crime-junkie-8ce498f299d7 | ep-daily-gist-chicago-70a82fe93a5c | ep-daily-tech-news-show-b576979e1fe8 | ep-daily-tech-news-show-c1904b8605f7 | ep-drink-champs-30c9a2d49f13 | ep-glt1412515089-373d5ba5007b | ep-it-s-a-thing-e339179dfad6 | ep-john-kiriakou-s-dead-drop-5815bfd00dc9 | ep-mrballen-podcast-strange-dark-mysterious-stories-ff4fc96fbd7f | ep-my-brother-my-brother-and-me-690c2661afc2 | ep-on-air-with-dan-and-alex2-574e4f303730 | ep-security-now-audio-2850b24903b2 | ep-the-brilliant-idiots-0bb9bf634c8e | ep-the-tim-dillon-show-f62bd5fa1cfe | ep-tosh-show-5f6894439bb6 | ep-two-hot-takes-d403ba318094 | ep-ai-cloud-essentials-e8dc897fbd6b (no-ad) | ep-oxide-and-friends-ce789ff5b62e (no-ad) | F1 stdev | Moderation blocked |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `claude-opus-5-6` | 0.929 | $0.4879 | 1.0s | 1.000 | 0.978 | 1.000 | 1.000 | 0.750 | 1.000 | 0.857 | 1.000 | 1.000 | 0.960 | 0.500 | 1.000 | 0.897 | 0.857 | 1.000 | 1.000 | 1.000 | PASS | PASS | 0.013 | - |
| `google/gemini-4-neon` | 0.896 | $0.4879 | 10.1s | 1.000 | 1.000 | 0.600 | 1.000 | 0.750 | 1.000 | 0.857 | 1.000 | 1.000 | 1.000 | 0.500 | 1.000 | 0.750 | 0.857 | 1.000 | 0.911 | 1.000 | PASS | PASS | 0.016 | - |
| `nvidia/nemotron-3.5-super-vl` | 0.895 | $0.0294 | 4.3s | 0.960 | 1.000 | 0.900 | 1.000 | 0.667 | 0.916 | 0.786 | 0.933 | 1.000 | 0.853 | 0.867 | 0.960 | 0.800 | 1.000 | 0.971 | 0.600 | 1.000 | PASS | PASS | 0.064 | - |
| `anthropic/claude-sonnet-5.6` | 0.889 | $0.2601 | 2.5s | 1.000 | 1.000 | 0.500 | 1.000 | 0.750 | 1.000 | 0.857 | 1.000 | 1.000 | 0.889 | 0.500 | 1.000 | 0.787 | 0.857 | 1.000 | 0.978 | 1.000 | PASS | PASS | 0.008 | - |
| `claude-fable-5-2` | 0.889 | $1.0624 | 1.8s | 1.000 | 1.000 | 0.600 | 1.000 | 0.750 | 1.000 | 0.857 | 1.000 | 1.000 | 0.800 | 0.500 | 1.000 | 0.787 | 0.857 | 1.000 | 0.956 | 1.000 | PASS | PASS | 0.022 | - |
| `claude-haiku-4-5-20251001` | 0.882 | $0.0928 | 0.5s | 0.909 | 1.000 | 1.000 | 0.889 | 0.667 | 1.000 | 0.857 | 1.000 | 1.000 | 0.800 | 0.333 | 1.000 | 0.800 | 0.857 | 1.000 | 0.889 | 1.000 | PASS | PASS | 0.000 | - |
| `meta/muse-spark-1.3` | 0.880 | $0.1705 | 6.4s | 1.000 | 1.000 | 0.500 | 1.000 | 0.667 | 0.988 | 0.857 | 1.000 | 1.000 | 0.889 | 0.667 | 1.000 | 0.800 | 1.000 | 1.000 | 0.600 | 1.000 | PASS | PASS | 0.002 | - |
| `google/gemini-helium` | 0.864 | $0.2317 | 6.6s | 1.000 | 0.956 | 0.500 | 1.000 | 0.717 | 0.920 | 0.857 | 1.000 | 1.000 | 0.860 | 0.300 | 1.000 | 0.750 | 0.943 | 1.000 | 0.889 | 1.000 | PASS | PASS | 0.039 | - |
| `google/gemini-3.8-flash` | 0.861 | $0.1270 | 7.1s | 1.000 | 0.911 | 0.500 | 1.000 | 0.683 | 0.910 | 0.857 | 1.000 | 1.000 | 0.889 | 0.533 | 0.773 | 0.717 | 1.000 | 1.000 | 0.857 | 1.000 | PASS | PASS | 0.031 | - |
| `anthropic/claude-haiku-5.5` | 0.860 | $0.0144 | 2.2s | 1.000 | 0.978 | 0.500 | 0.933 | 0.733 | 0.843 | 1.000 | 1.000 | 1.000 | 0.800 | 0.357 | 0.800 | 0.827 | 0.857 | 1.000 | 1.000 | 1.000 | PASS | PASS | 0.024 | - |
| `openai/gpt-6.3-astra` | 0.858 | $0.6104 | 2.2s | 1.000 | 1.000 | 0.400 | 1.000 | 0.667 | 1.000 | 1.000 | 1.000 | 1.000 | 0.909 | 0.500 | 1.000 | 0.706 | 0.857 | 1.000 | 0.545 | 1.000 | FAIL (1 FP) | PASS | 0.000 | - |
| `qwen/qwen4-35b-a3b` | 0.856 | $0.0025 | 1.4s | 1.000 | 1.000 | 0.460 | 1.000 | 0.717 | 0.926 | 0.814 | 1.000 | 1.000 | 0.827 | 0.407 | 0.800 | 0.843 | 0.893 | 1.000 | 0.866 | 1.000 | PASS | PASS | 0.039 | - |
| `qwen/qwen4-max` | 0.856 | $0.1337 | 3.3s | 1.000 | 0.933 | 0.440 | 1.000 | 0.717 | 0.881 | 0.857 | 1.000 | 1.000 | 0.923 | 0.533 | 1.000 | 0.750 | 0.622 | 1.000 | 0.889 | 1.000 | PASS | PASS | 0.029 | - |
| `meta/muse-ember-1.1` | 0.853 | $0.0148 | 3.5s | 1.000 | 1.000 | 0.500 | 1.000 | 0.683 | 0.843 | 0.857 | 1.000 | 1.000 | 0.960 | 0.320 | 0.813 | 0.750 | 0.886 | 1.000 | 0.889 | 1.000 | PASS | PASS | 0.031 | - |
| `mistralai/mistral-large-4-0` | 0.852 | $0.1274 | 11.9s | 1.000 | 1.000 | 0.500 | 1.000 | 0.667 | 0.917 | 0.857 | 1.000 | 1.000 | 0.889 | 0.633 | 0.800 | 0.750 | 0.886 | 1.000 | 0.589 | 1.000 | PASS | PASS | 0.020 | - |
| `google/gemini-3.5-flash-lite` | 0.852 | $0.0259 | 0.9s | 0.857 | 1.000 | 0.933 | 0.933 | 0.667 | 0.922 | 0.893 | 0.960 | 1.000 | 0.889 | 0.387 | 1.000 | 0.800 | 0.500 | 0.956 | 0.787 | 1.000 | PASS | PASS | 0.059 | - |
| `openai/gpt-6-luna` | 0.851 | $0.0095 | 3.4s | 1.000 | 1.000 | 0.400 | 1.000 | 0.640 | 0.880 | 0.914 | 1.000 | 1.000 | 0.927 | 0.400 | 0.960 | 0.732 | 0.914 | 1.000 | 0.705 | 1.000 | PASS | PASS | 0.032 | - |
| `openai/gpt-6.2-sol` | 0.851 | $0.1535 | 1.4s | 1.000 | 1.000 | 0.480 | 1.000 | 0.627 | 0.941 | 0.857 | 0.880 | 1.000 | 0.964 | 0.500 | 1.000 | 0.744 | 0.857 | 1.000 | 0.614 | 1.000 | PASS | PASS | 0.025 | - |
| `google/gemma-4-31b-it` | 0.845 | $0.0162 | 0.9s | 1.000 | 1.000 | 0.400 | 0.978 | 0.667 | 0.953 | 1.000 | 1.000 | 1.000 | 0.800 | 0.147 | 1.000 | 0.823 | 0.793 | 1.000 | 0.800 | 1.000 | FAIL (1 FP) | PASS | 0.026 | - |
| `z-ai/glm-5.4` | 0.839 | $0.1799 | 3.5s | 1.000 | 0.956 | 0.420 | 1.000 | 0.667 | 0.834 | 0.857 | 1.000 | 1.000 | 0.771 | 0.400 | 0.800 | 0.750 | 0.857 | 1.000 | 0.956 | 1.000 | PASS | PASS | 0.013 | - |
| `openai/gpt-6.1-terra` | 0.835 | $0.0806 | 2.4s | 1.000 | 1.000 | 0.320 | 0.971 | 0.667 | 0.907 | 0.886 | 1.000 | 1.000 | 0.785 | 0.600 | 0.800 | 0.715 | 0.971 | 1.000 | 0.578 | 1.000 | FAIL (1 FP) | PASS | 0.034 | - |
| `mistralai/mistral-5-flash` | 0.828 | $0.0095 | 2.6s | 0.978 | 1.000 | 0.500 | 1.000 | 0.683 | 0.889 | 0.793 | 1.000 | 1.000 | 0.978 | 0.327 | 0.800 | 0.765 | 0.836 | 0.933 | 0.596 | 1.000 | PASS | PASS | 0.040 | - |
| `deepseek/deepseek-v4-pro-0813` | 0.826 | $0.0815 | 2.7s | 1.000 | 0.978 | 0.500 | 0.949 | 0.653 | 0.884 | 0.914 | 0.827 | 1.000 | 0.870 | 0.307 | 0.800 | 0.797 | 0.776 | 1.000 | 0.796 | 1.000 | FAIL (1 FP) | PASS | 0.067 | - |
| `x-ai/grok-4.7` | 0.822 | $0.4359 | 19.4s | 1.000 | 1.000 | 0.440 | 1.000 | 0.653 | 0.929 | 0.857 | 0.920 | 1.000 | 0.785 | 0.360 | 0.800 | 0.790 | 0.886 | 1.000 | 0.545 | 1.000 | FAIL (1 FP) | PASS | 0.038 | - |
| `z-ai/glm-5.3-flash` | 0.821 | $0.0206 | 4.3s | 0.960 | 0.978 | 0.460 | 0.876 | 0.700 | 0.796 | 0.857 | 0.867 | 0.971 | 0.853 | 0.440 | 0.800 | 0.823 | 0.881 | 0.950 | 0.748 | 1.000 | FAIL (1 FP) | PASS | 0.078 | - |
| `thinkingmachines/inkling-2-small` | 0.810 | $0.0289 | 4.0s | 1.000 | 0.950 | 0.500 | 0.978 | 0.657 | 0.746 | 0.886 | 0.960 | 1.000 | 0.800 | 0.400 | 0.800 | 0.750 | 0.805 | 1.000 | 0.545 | 1.000 | PASS | PASS | 0.050 | - |
| `deepseek/deepseek-v4.1-flash-1214` | 0.807 | $0.0169 | 1.7s | 1.000 | 0.898 | 0.400 | 1.000 | 0.600 | 0.842 | 1.000 | 0.920 | 0.956 | 0.909 | 0.400 | 0.747 | 0.741 | 0.700 | 1.000 | 0.614 | 1.000 | PASS | PASS | 0.033 | - |
| `qwen/qwen3.8-flash` | 0.806 | $0.0255 | 16.2s | 1.000 | 0.978 | 0.400 | 1.000 | 0.640 | 0.739 | 0.871 | 0.960 | 1.000 | 0.793 | 0.387 | 0.800 | 0.733 | 0.793 | 1.000 | 0.614 | 1.000 | FAIL (1 FP) | PASS | 0.040 | - |
| `thinkingmachines/inkling-2-mini` | 0.770 | $0.0064 | 7.4s | 0.809 | 0.906 | 0.320 | 0.813 | 0.607 | 0.720 | 0.836 | 0.933 | 0.933 | 0.770 | 0.247 | 0.800 | 0.790 | 0.836 | 1.000 | 0.773 | 1.000 | PASS | PASS | 0.095 | - |
| `google/gemma-4-26b-a4b-it` | 0.761 | $0.0052 | 0.6s | 0.894 | 1.000 | 0.640 | 0.933 | 0.687 | 0.826 | 0.594 | 0.900 | 0.933 | 0.756 | 0.264 | 0.720 | 0.667 | 0.717 | 0.853 | 0.720 | 0.840 | FAIL (1 FP) | PASS | 0.080 | - |
| `jev-latest (decision)` | 0.733 | $0.0047 | 0.5s | 0.747 | 0.857 | 0.667 | 1.000 | 1.000 | 0.458 | 0.857 | 1.000 | 0.814 | 0.622 | 0.000 | 1.000 | 0.923 | 0.500 | 0.171 | 0.850 | 1.000 | PASS | PASS | 0.036 | - |
| `google/gemini-decision-2 (decision)` | 0.729 | $0.0119 | 2.0s | 0.800 | 0.857 | 0.667 | 1.000 | 0.750 | 0.364 | 0.667 | 1.000 | 0.857 | 0.667 | 0.000 | 1.000 | 0.923 | 0.800 | 0.286 | 0.750 | 1.000 | PASS | PASS | 0.000 | - |
| `openai/gpt-6-luna-decisions (decision)` | 0.728 | $0.0169 | 1.7s | 0.600 | 0.857 | 1.000 | 1.000 | 0.750 | 0.500 | 0.857 | 1.000 | 0.600 | 0.667 | 0.000 | 1.000 | 0.714 | 0.800 | 0.286 | 0.750 | 1.000 | PASS | PASS | 0.000 | - |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.721 | unknown | 3.0s | 0.600 | 0.857 | 1.000 | 1.000 | 0.750 | 0.308 | 0.857 | 1.000 | 0.857 | 0.667 | 0.000 | 1.000 | 0.923 | 0.400 | 0.286 | 0.750 | 1.000 | PASS | PASS | 0.000 | - |
| `liquid/d1.3 (decision)` | 0.703 | unknown | 2.7s | 0.444 | 0.857 | 0.667 | 1.000 | 0.750 | 0.286 | 0.667 | 1.000 | 0.857 | 0.667 | 0.000 | 1.000 | 0.923 | 0.800 | 0.286 | 0.750 | 1.000 | PASS | PASS | 0.000 | - |
| `cloudflare/clef-2 (decision)` | 0.699 | $0.0384 | 2.3s | 0.600 | 0.857 | 0.667 | 1.000 | 0.750 | 0.308 | 0.590 | 1.000 | 0.857 | 0.667 | 0.000 | 1.000 | 0.756 | 0.800 | 0.286 | 0.750 | 1.000 | PASS | PASS | 0.013 | - |
| `baseten/bison-1 (decision)` | 0.693 | unknown | 10.2s | 0.800 | 0.857 | 0.667 | 1.000 | 0.750 | 0.154 | 0.857 | 1.000 | 0.750 | 0.667 | 0.000 | 0.800 | 0.923 | 0.800 | 0.000 | 0.750 | 1.000 | PASS | PASS | 0.000 | - |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.521 | $0.0042 | 1.6s | 0.500 | 0.000 | 0.667 | 1.000 | 0.571 | 0.000 | 0.667 | 1.000 | 0.571 | 0.286 | 0.000 | 0.500 | 0.923 | 0.500 | 0.000 | 0.667 | 1.000 | PASS | PASS | 0.000 | - |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.423 | $0.0123 | 25.6s | 0.130 | 0.876 | 0.333 | 0.667 | 0.067 | 0.029 | 0.762 | 0.400 | 0.526 | 0.329 | 0.000 | 0.720 | 0.511 | 0.620 | 0.190 | 0.246 | 0.787 | PASS | PASS | 0.162 | - |

---

## Detailed Results

### Per-Model Detail

Full per-model profile: F1 averaged across episodes, total cost per episode at current pricing, p50 / p95 latency, JSON compliance, parse-failure rate, extraction-method distribution, and verbosity / truncation telemetry. `json_array_direct` and, on json_object calls, `json_object_ads_key` are the clean extraction methods; the rest are recovery paths. The verbosity row flags models that emit long `reason` fields or run out of token budget mid-response. Ordered by F1 descending.

#### `claude-opus-5-6`

- F1 (avg across episodes): **0.929**
- Total cost / episode: **$0.4879**
- p50 / p95 latency: 1.04s / 3.09s
- JSON compliance: 1.00
- JSON mode: prompt-inject (0% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 577/577 detections (100%); the rest stay uncategorized (resolver: production)

#### `google/gemini-4-neon`

- F1 (avg across episodes): **0.896**
- Total cost / episode: **$0.4879**
- p50 / p95 latency: 10.11s / 36.23s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 511/1110 calls over 1024 output tokens (46.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 573/573 detections (100%); the rest stay uncategorized (resolver: production)

#### `nvidia/nemotron-3.5-super-vl`

- F1 (avg across episodes): **0.895**
- Total cost / episode: **$0.0294**
- p50 / p95 latency: 4.28s / 20.02s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 1.1%
- Extraction methods: `json_object_ads_key`: 1097, `json_object_single_ad_truncated`: 1, `parse_failure`: 12
- Verbosity: 929/1110 calls over 1024 output tokens (83.7%); 12 hit max_tokens (1.1%); 1 salvaged from truncated JSON (0.1%)
- Segment category named on 725/726 detections (100%); the rest stay uncategorized (resolver: production)

#### `anthropic/claude-sonnet-5.6`

- F1 (avg across episodes): **0.889**
- Total cost / episode: **$0.2601**
- p50 / p95 latency: 2.45s / 6.07s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 2/1110 calls over 1024 output tokens (0.2%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 531/531 detections (100%); the rest stay uncategorized (resolver: production)

#### `claude-fable-5-2`

- F1 (avg across episodes): **0.889**
- Total cost / episode: **$1.0624**
- p50 / p95 latency: 1.81s / 9.09s
- JSON compliance: 1.00
- JSON mode: prompt-inject (0% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 30/1110 calls over 1024 output tokens (2.7%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 599/599 detections (100%); the rest stay uncategorized (resolver: production)

#### `claude-haiku-4-5-20251001`

- F1 (avg across episodes): **0.882**
- Total cost / episode: **$0.0928**
- p50 / p95 latency: 0.49s / 4.62s
- JSON compliance: 0.60
- JSON mode: prompt-inject (0% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `markdown_code_block`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 1210/1210 detections (100%); the rest stay uncategorized (resolver: production)

#### `meta/muse-spark-1.3`

- F1 (avg across episodes): **0.880**
- Total cost / episode: **$0.1705**
- p50 / p95 latency: 6.36s / 25.32s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 614/1110 calls over 1024 output tokens (55.3%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 538/538 detections (100%); the rest stay uncategorized (resolver: production)

#### `google/gemini-helium`

- F1 (avg across episodes): **0.864**
- Total cost / episode: **$0.2317**
- p50 / p95 latency: 6.59s / 19.30s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 2.3%
- Extraction methods: `json_object_ads_key`: 1082, `json_object_single_ad_truncated`: 3, `parse_failure`: 25
- Verbosity: 525/1110 calls over 1024 output tokens (47.3%); 28 hit max_tokens (2.5%); 3 salvaged from truncated JSON (0.3%)
- Segment category named on 561/564 detections (99%); the rest stay uncategorized (resolver: production)

#### `google/gemini-3.8-flash`

- F1 (avg across episodes): **0.861**
- Total cost / episode: **$0.1270**
- p50 / p95 latency: 7.12s / 27.24s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.1%
- Extraction methods: `json_object_ads_key`: 1097, `json_object_single_ad_truncated`: 11, `parse_failure`: 1, `regex_json_array`: 1
- Verbosity: 456/1110 calls over 1024 output tokens (41.1%); 12 hit max_tokens (1.1%); 11 salvaged from truncated JSON (1.0%)
- Segment category named on 520/531 detections (98%); the rest stay uncategorized (resolver: production)

#### `anthropic/claude-haiku-5.5`

- F1 (avg across episodes): **0.860**
- Total cost / episode: **$0.0144**
- p50 / p95 latency: 2.19s / 6.07s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_array_direct`: 39, `json_object_ads_key`: 1071
- Verbosity: 119/1110 calls over 1024 output tokens (10.7%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 616/616 detections (100%); the rest stay uncategorized (resolver: production)

#### `openai/gpt-6.3-astra`

- F1 (avg across episodes): **0.858**
- Total cost / episode: **$0.6104**
- p50 / p95 latency: 2.21s / 4.14s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 602/602 detections (100%); the rest stay uncategorized (resolver: production)

#### `qwen/qwen4-35b-a3b`

- F1 (avg across episodes): **0.856**
- Total cost / episode: **$0.0025**
- p50 / p95 latency: 1.41s / 9.38s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.5%
- Extraction methods: `json_object_ads_key`: 1104, `parse_failure`: 6
- Verbosity: 164/1110 calls over 1024 output tokens (14.8%); 6 hit max_tokens (0.5%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 675/675 detections (100%); the rest stay uncategorized (resolver: production)

#### `qwen/qwen4-max`

- F1 (avg across episodes): **0.856**
- Total cost / episode: **$0.1337**
- p50 / p95 latency: 3.33s / 17.53s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.2%
- Extraction methods: `json_object_ads_key`: 1108, `parse_failure`: 2
- Verbosity: 132/1110 calls over 1024 output tokens (11.9%); 1 hit max_tokens (0.1%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 612/612 detections (100%); the rest stay uncategorized (resolver: production)

#### `meta/muse-ember-1.1`

- F1 (avg across episodes): **0.853**
- Total cost / episode: **$0.0148**
- p50 / p95 latency: 3.49s / 15.11s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 734/1110 calls over 1024 output tokens (66.1%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 630/630 detections (100%); the rest stay uncategorized (resolver: production)

#### `mistralai/mistral-large-4-0`

- F1 (avg across episodes): **0.852**
- Total cost / episode: **$0.1274**
- p50 / p95 latency: 11.90s / 67.88s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.1%
- Extraction methods: `json_object_ads_key`: 1109, `parse_failure`: 1
- Verbosity: 672/1110 calls over 1024 output tokens (60.5%); 1 hit max_tokens (0.1%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 785/785 detections (100%); the rest stay uncategorized (resolver: production)

#### `google/gemini-3.5-flash-lite`

- F1 (avg across episodes): **0.852**
- Total cost / episode: **$0.0259**
- p50 / p95 latency: 0.88s / 1.50s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 1136/1136 detections (100%); the rest stay uncategorized (resolver: production)

#### `openai/gpt-6-luna`

- F1 (avg across episodes): **0.851**
- Total cost / episode: **$0.0095**
- p50 / p95 latency: 3.45s / 12.39s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 94/1110 calls over 1024 output tokens (8.5%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 612/612 detections (100%); the rest stay uncategorized (resolver: production)

#### `openai/gpt-6.2-sol`

- F1 (avg across episodes): **0.851**
- Total cost / episode: **$0.1535**
- p50 / p95 latency: 1.37s / 4.45s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 942, `json_object_no_ads`: 167, `json_object_single_ad`: 1
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 565/565 detections (100%); the rest stay uncategorized (resolver: production)

#### `google/gemma-4-31b-it`

- F1 (avg across episodes): **0.845**
- Total cost / episode: **$0.0162**
- p50 / p95 latency: 0.86s / 2.37s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 1233/1233 detections (100%); the rest stay uncategorized (resolver: production)

#### `z-ai/glm-5.4`

- F1 (avg across episodes): **0.839**
- Total cost / episode: **$0.1799**
- p50 / p95 latency: 3.45s / 17.33s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 492/1110 calls over 1024 output tokens (44.3%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 655/655 detections (100%); the rest stay uncategorized (resolver: production)

#### `openai/gpt-6.1-terra`

- F1 (avg across episodes): **0.835**
- Total cost / episode: **$0.0806**
- p50 / p95 latency: 2.43s / 9.49s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 5/1110 calls over 1024 output tokens (0.5%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 569/569 detections (100%); the rest stay uncategorized (resolver: production)

#### `mistralai/mistral-5-flash`

- F1 (avg across episodes): **0.828**
- Total cost / episode: **$0.0095**
- p50 / p95 latency: 2.57s / 22.43s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 379/1110 calls over 1024 output tokens (34.1%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 610/610 detections (100%); the rest stay uncategorized (resolver: production)

#### `deepseek/deepseek-v4-pro-0813`

- F1 (avg across episodes): **0.826**
- Total cost / episode: **$0.0815**
- p50 / p95 latency: 2.73s / 82.53s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 1.1%
- Extraction methods: `json_object_ads_key`: 1098, `parse_failure`: 12
- Verbosity: 302/1110 calls over 1024 output tokens (27.2%); 12 hit max_tokens (1.1%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 882/882 detections (100%); the rest stay uncategorized (resolver: production)

#### `x-ai/grok-4.7`

- F1 (avg across episodes): **0.822**
- Total cost / episode: **$0.4359**
- p50 / p95 latency: 19.39s / 156.91s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 731/1110 calls over 1024 output tokens (65.9%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 613/613 detections (100%); the rest stay uncategorized (resolver: production)

#### `z-ai/glm-5.3-flash`

- F1 (avg across episodes): **0.821**
- Total cost / episode: **$0.0206**
- p50 / p95 latency: 4.33s / 34.13s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.5%
- Extraction methods: `json_array_direct`: 2, `json_object_ads_key`: 1060, `json_object_no_ads`: 33, `json_object_single_ad`: 8, `json_object_single_ad_truncated`: 2, `parse_failure`: 5
- Verbosity: 469/1110 calls over 1024 output tokens (42.3%); 7 hit max_tokens (0.6%); 2 salvaged from truncated JSON (0.2%)
- Segment category named on 607/609 detections (100%); the rest stay uncategorized (resolver: production)

#### `thinkingmachines/inkling-2-small`

- F1 (avg across episodes): **0.810**
- Total cost / episode: **$0.0289**
- p50 / p95 latency: 4.00s / 27.66s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 1.4%
- Extraction methods: `json_object_ads_key`: 1094, `parse_failure`: 16
- Verbosity: 709/1110 calls over 1024 output tokens (63.9%); 16 hit max_tokens (1.4%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 686/686 detections (100%); the rest stay uncategorized (resolver: production)

#### `deepseek/deepseek-v4.1-flash-1214`

- F1 (avg across episodes): **0.807**
- Total cost / episode: **$0.0169**
- p50 / p95 latency: 1.68s / 12.86s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 278/1110 calls over 1024 output tokens (25.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 705/705 detections (100%); the rest stay uncategorized (resolver: production)

#### `qwen/qwen3.8-flash`

- F1 (avg across episodes): **0.806**
- Total cost / episode: **$0.0255**
- p50 / p95 latency: 16.25s / 92.61s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.8%
- Extraction methods: `json_object_ads_key`: 1101, `parse_failure`: 9
- Verbosity: 621/1110 calls over 1024 output tokens (55.9%); 9 hit max_tokens (0.8%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 630/630 detections (100%); the rest stay uncategorized (resolver: production)

#### `thinkingmachines/inkling-2-mini`

- F1 (avg across episodes): **0.770**
- Total cost / episode: **$0.0064**
- p50 / p95 latency: 7.36s / 59.14s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 8.2%
- Extraction methods: `json_object_ads_key`: 1019, `parse_failure`: 91
- Verbosity: 685/1110 calls over 1024 output tokens (61.7%); 91 hit max_tokens (8.2%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 638/638 detections (100%); the rest stay uncategorized (resolver: production)

#### `google/gemma-4-26b-a4b-it`

- F1 (avg across episodes): **0.761**
- Total cost / episode: **$0.0052**
- p50 / p95 latency: 0.58s / 1.88s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1109, `json_object_single_ad_truncated`: 1
- Verbosity: 1/1110 calls over 1024 output tokens (0.1%); 1 hit max_tokens (0.1%); 1 salvaged from truncated JSON (0.1%)
- Segment category named on 1334/1335 detections (100%); the rest stay uncategorized (resolver: production)

#### `jev-latest (decision)`

- F1 (avg across episodes): **0.733**
- Total cost / episode: **$0.0047**
- Known native request cost: USD 0.444423462; 0 requests with unknown cost
- Native usage: 1556 requests; 0 requests with unknown tokens
- p50 / p95 latency: 0.46s / 0.66s
- JSON compliance: n/a
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 155/1110 calls over 1024 output tokens (14.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 334/334 detections (100%); the rest stay uncategorized (resolver: production)

#### `google/gemini-decision-2 (decision)`

- F1 (avg across episodes): **0.729**
- Total cost / episode: **$0.0119**
- Known native request cost: USD 1.1347205; 0 requests with unknown cost
- Native usage: 1570 requests; 0 requests with unknown tokens
- p50 / p95 latency: 2.02s / 2.85s
- JSON compliance: n/a
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 340/340 detections (100%); the rest stay uncategorized (resolver: production)

#### `openai/gpt-6-luna-decisions (decision)`

- F1 (avg across episodes): **0.728**
- Total cost / episode: **$0.0169**
- Known native request cost: USD 1.6089165; 0 requests with unknown cost
- Native usage: 1645 requests; 0 requests with unknown tokens
- p50 / p95 latency: 1.71s / 2.40s
- JSON compliance: n/a
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 410/410 detections (100%); the rest stay uncategorized (resolver: production)

#### `perplexity/pplx-decider-v1.2 (decision)`

- F1 (avg across episodes): **0.721**
- Total cost / episode: **unknown**
- Known native request cost: USD 0.21989270; 67 requests with unknown cost
- Native usage: 1667 requests; 67 requests with unknown tokens
- p50 / p95 latency: 2.96s / 5.48s
- JSON compliance: n/a
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 370/370 detections (100%); the rest stay uncategorized (resolver: production)

#### `liquid/d1.3 (decision)`

- F1 (avg across episodes): **0.703**
- Total cost / episode: **unknown**
- Known native request cost: USD 0.22323430; 86 requests with unknown cost
- Native usage: 1741 requests; 86 requests with unknown tokens
- p50 / p95 latency: 2.65s / 4.85s
- JSON compliance: n/a
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 350/350 detections (100%); the rest stay uncategorized (resolver: production)

#### `cloudflare/clef-2 (decision)`

- F1 (avg across episodes): **0.699**
- Total cost / episode: **$0.0384**
- Known native request cost: USD 3.65061384; 0 requests with unknown cost
- Native usage: 1839 requests; 0 requests with unknown tokens
- p50 / p95 latency: 2.29s / 3.31s
- JSON compliance: n/a
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 352/352 detections (100%); the rest stay uncategorized (resolver: production)

#### `baseten/bison-1 (decision)`

- F1 (avg across episodes): **0.693**
- Total cost / episode: **unknown**
- Known native request cost: USD 1.2243511; 682 requests with unknown cost
- Native usage: 2267 requests; 682 requests with unknown tokens
- p50 / p95 latency: 10.22s / 22.32s
- JSON compliance: n/a
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 355/355 detections (100%); the rest stay uncategorized (resolver: production)

#### `microsoft/microsoft-decision-1.1 (decision)`

- F1 (avg across episodes): **0.521**
- Total cost / episode: **$0.0042**
- Known native request cost: USD 0.401967930; 0 requests with unknown cost
- Native usage: 1410 requests; 0 requests with unknown tokens
- p50 / p95 latency: 1.58s / 2.36s
- JSON compliance: n/a
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 0.0%
- Extraction methods: `json_object_ads_key`: 1110
- Verbosity: 0/1110 calls over 1024 output tokens (0.0%); 0 hit max_tokens (0.0%); 0 salvaged from truncated JSON (0.0%)
- Segment category named on 235/235 detections (100%); the rest stay uncategorized (resolver: production)

#### `nvidia/nemotron-3.5-lightning (free variant available)`

- F1 (avg across episodes): **0.423**
- Total cost / episode: **$0.0123**
- p50 / p95 latency: 25.57s / 53.81s
- JSON compliance: 1.00
- JSON mode: native (100% native, 1110 calls)
- Parse failure rate: 25.9%
- Extraction methods: `json_object_ads_key`: 821, `json_object_no_ads`: 1, `json_object_single_ad_truncated`: 1, `parse_failure`: 287
- Verbosity: 1090/1110 calls over 1024 output tokens (98.2%); 288 hit max_tokens (25.9%); 1 salvaged from truncated JSON (0.1%)
- Segment category named on 364/365 detections (100%); the rest stay uncategorized (resolver: production)


### Per-Episode Detail

One subsection per episode, showing how every model performed on it. Ad-bearing episodes show F1 and the stdev across trials (high stdev means the number is noisy). The no-ad episode shows PASS / FAIL on the negative control: PASS is zero false positives across all windows, FAIL is a flagged non-ad, with the count.

#### `ep-ai-cloud-essentials-e8dc897fbd6b`: How Physical AI is Streamlining Engineering

- Podcast: ai-cloud-essentials
- Duration: 16.4 min
- Truth: no-ads episode

| Model | Result | FP count |
|-------|--------|----------|
| `anthropic/claude-haiku-5.5` | PASS | 0 |
| `anthropic/claude-sonnet-5.6` | PASS | 0 |
| `baseten/bison-1 (decision)` | PASS | 0 |
| `claude-fable-5-2` | PASS | 0 |
| `claude-haiku-4-5-20251001` | PASS | 0 |
| `claude-opus-5-6` | PASS | 0 |
| `cloudflare/clef-2 (decision)` | PASS | 0 |
| `deepseek/deepseek-v4.1-flash-1214` | PASS | 0 |
| `google/gemini-3.5-flash-lite` | PASS | 0 |
| `google/gemini-3.8-flash` | PASS | 0 |
| `google/gemini-4-neon` | PASS | 0 |
| `google/gemini-decision-2 (decision)` | PASS | 0 |
| `google/gemini-helium` | PASS | 0 |
| `jev-latest (decision)` | PASS | 0 |
| `liquid/d1.3 (decision)` | PASS | 0 |
| `meta/muse-ember-1.1` | PASS | 0 |
| `meta/muse-spark-1.3` | PASS | 0 |
| `microsoft/microsoft-decision-1.1 (decision)` | PASS | 0 |
| `mistralai/mistral-5-flash` | PASS | 0 |
| `mistralai/mistral-large-4-0` | PASS | 0 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | PASS | 0 |
| `nvidia/nemotron-3.5-super-vl` | PASS | 0 |
| `openai/gpt-6-luna` | PASS | 0 |
| `openai/gpt-6-luna-decisions (decision)` | PASS | 0 |
| `openai/gpt-6.2-sol` | PASS | 0 |
| `perplexity/pplx-decider-v1.2 (decision)` | PASS | 0 |
| `qwen/qwen4-35b-a3b` | PASS | 0 |
| `qwen/qwen4-max` | PASS | 0 |
| `thinkingmachines/inkling-2-mini` | PASS | 0 |
| `thinkingmachines/inkling-2-small` | PASS | 0 |
| `z-ai/glm-5.4` | PASS | 0 |
| `deepseek/deepseek-v4-pro-0813` | FAIL | 1 |
| `google/gemma-4-26b-a4b-it` | FAIL | 1 |
| `google/gemma-4-31b-it` | FAIL | 1 |
| `openai/gpt-6.1-terra` | FAIL | 1 |
| `openai/gpt-6.3-astra` | FAIL | 1 |
| `qwen/qwen3.8-flash` | FAIL | 1 |
| `x-ai/grok-4.7` | FAIL | 1 |
| `z-ai/glm-5.3-flash` | FAIL | 1 |

#### `ep-andy-and-ari-e774e8022fab`: Indiana LOADS UP on the edge before Big Ten play vs Northwestern thanks to court ruling | Oregon at USC Deep DIVE | Trinidad Chambliss, QB1 in NFL Draft? Why the SEC is STEALING Big Ten's TV power

- Podcast: andy-and-ari
- Duration: 75.1 min
- Truth ads: 5

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-haiku-5.5` | 1.000 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 1.000 | 0.000 |
| `deepseek/deepseek-v4.1-flash-1214` | 1.000 | 0.000 |
| `google/gemini-3.8-flash` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `google/gemini-helium` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 1.000 | 0.000 |
| `meta/muse-ember-1.1` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `mistralai/mistral-large-4-0` | 1.000 | 0.000 |
| `openai/gpt-6-luna` | 1.000 | 0.000 |
| `openai/gpt-6.1-terra` | 1.000 | 0.000 |
| `openai/gpt-6.2-sol` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `qwen/qwen3.8-flash` | 1.000 | 0.000 |
| `qwen/qwen4-35b-a3b` | 1.000 | 0.000 |
| `qwen/qwen4-max` | 1.000 | 0.000 |
| `thinkingmachines/inkling-2-small` | 1.000 | 0.000 |
| `x-ai/grok-4.7` | 1.000 | 0.000 |
| `z-ai/glm-5.4` | 1.000 | 0.000 |
| `mistralai/mistral-5-flash` | 0.978 | 0.050 |
| `nvidia/nemotron-3.5-super-vl` | 0.960 | 0.089 |
| `z-ai/glm-5.3-flash` | 0.960 | 0.089 |
| `claude-haiku-4-5-20251001` | 0.909 | 0.000 |
| `google/gemma-4-26b-a4b-it` | 0.894 | 0.116 |
| `google/gemini-3.5-flash-lite` | 0.857 | 0.319 |
| `thinkingmachines/inkling-2-mini` | 0.809 | 0.091 |
| `baseten/bison-1 (decision)` | 0.800 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.800 | 0.000 |
| `jev-latest (decision)` | 0.747 | 0.073 |
| `openai/gpt-6-luna-decisions (decision)` | 0.600 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.600 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.600 | 0.091 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.500 | 0.000 |
| `liquid/d1.3 (decision)` | 0.444 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.130 | 0.180 |

#### `ep-crime-junkie-8ce498f299d7`: MISSING: Christopher “Cole” Thomas

- Podcast: crime-junkie
- Duration: 48.2 min
- Truth ads: 4

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-haiku-4-5-20251001` | 1.000 | 0.000 |
| `google/gemini-3.5-flash-lite` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `google/gemma-4-26b-a4b-it` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 1.000 | 0.000 |
| `meta/muse-ember-1.1` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `mistralai/mistral-5-flash` | 1.000 | 0.000 |
| `mistralai/mistral-large-4-0` | 1.000 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 1.000 | 0.000 |
| `openai/gpt-6-luna` | 1.000 | 0.000 |
| `openai/gpt-6.1-terra` | 1.000 | 0.000 |
| `openai/gpt-6.2-sol` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `qwen/qwen4-35b-a3b` | 1.000 | 0.000 |
| `x-ai/grok-4.7` | 1.000 | 0.000 |
| `anthropic/claude-haiku-5.5` | 0.978 | 0.050 |
| `claude-opus-5-6` | 0.978 | 0.050 |
| `deepseek/deepseek-v4-pro-0813` | 0.978 | 0.050 |
| `qwen/qwen3.8-flash` | 0.978 | 0.050 |
| `z-ai/glm-5.3-flash` | 0.978 | 0.050 |
| `google/gemini-helium` | 0.956 | 0.061 |
| `z-ai/glm-5.4` | 0.956 | 0.061 |
| `thinkingmachines/inkling-2-small` | 0.950 | 0.112 |
| `qwen/qwen4-max` | 0.933 | 0.061 |
| `google/gemini-3.8-flash` | 0.911 | 0.050 |
| `thinkingmachines/inkling-2-mini` | 0.906 | 0.103 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.898 | 0.100 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.876 | 0.137 |
| `baseten/bison-1 (decision)` | 0.857 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.857 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.857 | 0.000 |
| `jev-latest (decision)` | 0.857 | 0.000 |
| `liquid/d1.3 (decision)` | 0.857 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.857 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.857 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.000 | 0.000 |

#### `ep-daily-gist-chicago-70a82fe93a5c`: Suburban apartment market heats up

- Podcast: daily-gist-chicago
- Duration: 21.2 min
- Truth ads: 2

| Model | F1 | F1 stdev |
|-------|----|----------|
| `claude-haiku-4-5-20251001` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 1.000 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 1.000 | 0.000 |
| `google/gemini-3.5-flash-lite` | 0.933 | 0.149 |
| `nvidia/nemotron-3.5-super-vl` | 0.900 | 0.224 |
| `baseten/bison-1 (decision)` | 0.667 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.667 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.667 | 0.000 |
| `jev-latest (decision)` | 0.667 | 0.000 |
| `liquid/d1.3 (decision)` | 0.667 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.667 | 0.000 |
| `google/gemma-4-26b-a4b-it` | 0.640 | 0.219 |
| `claude-fable-5-2` | 0.600 | 0.224 |
| `google/gemini-4-neon` | 0.600 | 0.224 |
| `anthropic/claude-haiku-5.5` | 0.500 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 0.500 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 0.500 | 0.000 |
| `google/gemini-3.8-flash` | 0.500 | 0.000 |
| `google/gemini-helium` | 0.500 | 0.000 |
| `meta/muse-ember-1.1` | 0.500 | 0.000 |
| `meta/muse-spark-1.3` | 0.500 | 0.000 |
| `mistralai/mistral-5-flash` | 0.500 | 0.000 |
| `mistralai/mistral-large-4-0` | 0.500 | 0.000 |
| `thinkingmachines/inkling-2-small` | 0.500 | 0.173 |
| `openai/gpt-6.2-sol` | 0.480 | 0.045 |
| `qwen/qwen4-35b-a3b` | 0.460 | 0.055 |
| `z-ai/glm-5.3-flash` | 0.460 | 0.055 |
| `qwen/qwen4-max` | 0.440 | 0.055 |
| `x-ai/grok-4.7` | 0.440 | 0.055 |
| `z-ai/glm-5.4` | 0.420 | 0.045 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.400 | 0.000 |
| `google/gemma-4-31b-it` | 0.400 | 0.000 |
| `openai/gpt-6-luna` | 0.400 | 0.000 |
| `openai/gpt-6.3-astra` | 0.400 | 0.000 |
| `qwen/qwen3.8-flash` | 0.400 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.333 | 0.471 |
| `openai/gpt-6.1-terra` | 0.320 | 0.179 |
| `thinkingmachines/inkling-2-mini` | 0.320 | 0.179 |

#### `ep-daily-tech-news-show-b576979e1fe8`: Motorola Razr Fold is a Noble Competitor to the Galaxy Z Fold 7 - DTNS 5269

- Podcast: daily-tech-news-show
- Duration: 34.6 min
- Truth ads: 4

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `baseten/bison-1 (decision)` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `cloudflare/clef-2 (decision)` | 1.000 | 0.000 |
| `deepseek/deepseek-v4.1-flash-1214` | 1.000 | 0.000 |
| `google/gemini-3.8-flash` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `google/gemini-decision-2 (decision)` | 1.000 | 0.000 |
| `google/gemini-helium` | 1.000 | 0.000 |
| `jev-latest (decision)` | 1.000 | 0.000 |
| `liquid/d1.3 (decision)` | 1.000 | 0.000 |
| `meta/muse-ember-1.1` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 1.000 | 0.000 |
| `mistralai/mistral-5-flash` | 1.000 | 0.000 |
| `mistralai/mistral-large-4-0` | 1.000 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 1.000 | 0.000 |
| `openai/gpt-6-luna` | 1.000 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 1.000 | 0.000 |
| `openai/gpt-6.2-sol` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 1.000 | 0.000 |
| `qwen/qwen3.8-flash` | 1.000 | 0.000 |
| `qwen/qwen4-35b-a3b` | 1.000 | 0.000 |
| `qwen/qwen4-max` | 1.000 | 0.000 |
| `x-ai/grok-4.7` | 1.000 | 0.000 |
| `z-ai/glm-5.4` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 0.978 | 0.050 |
| `thinkingmachines/inkling-2-small` | 0.978 | 0.050 |
| `openai/gpt-6.1-terra` | 0.971 | 0.064 |
| `deepseek/deepseek-v4-pro-0813` | 0.949 | 0.070 |
| `google/gemini-3.5-flash-lite` | 0.933 | 0.061 |
| `google/gemma-4-26b-a4b-it` | 0.933 | 0.061 |
| `anthropic/claude-haiku-5.5` | 0.933 | 0.149 |
| `claude-haiku-4-5-20251001` | 0.889 | 0.000 |
| `z-ai/glm-5.3-flash` | 0.876 | 0.137 |
| `thinkingmachines/inkling-2-mini` | 0.813 | 0.272 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.667 | 0.000 |

#### `ep-daily-tech-news-show-c1904b8605f7`: Switch 2 Prices Rise, Forecast Drops - DTNS 5265

- Podcast: daily-tech-news-show
- Duration: 38.6 min
- Truth ads: 5

| Model | F1 | F1 stdev |
|-------|----|----------|
| `jev-latest (decision)` | 1.000 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 0.750 | 0.000 |
| `baseten/bison-1 (decision)` | 0.750 | 0.000 |
| `claude-fable-5-2` | 0.750 | 0.000 |
| `claude-opus-5-6` | 0.750 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.750 | 0.000 |
| `google/gemini-4-neon` | 0.750 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.750 | 0.000 |
| `liquid/d1.3 (decision)` | 0.750 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.750 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.750 | 0.000 |
| `anthropic/claude-haiku-5.5` | 0.733 | 0.037 |
| `google/gemini-helium` | 0.717 | 0.046 |
| `qwen/qwen4-35b-a3b` | 0.717 | 0.046 |
| `qwen/qwen4-max` | 0.717 | 0.046 |
| `z-ai/glm-5.3-flash` | 0.700 | 0.046 |
| `google/gemma-4-26b-a4b-it` | 0.687 | 0.064 |
| `google/gemini-3.8-flash` | 0.683 | 0.037 |
| `meta/muse-ember-1.1` | 0.683 | 0.037 |
| `mistralai/mistral-5-flash` | 0.683 | 0.037 |
| `claude-haiku-4-5-20251001` | 0.667 | 0.000 |
| `google/gemini-3.5-flash-lite` | 0.667 | 0.000 |
| `google/gemma-4-31b-it` | 0.667 | 0.000 |
| `meta/muse-spark-1.3` | 0.667 | 0.000 |
| `mistralai/mistral-large-4-0` | 0.667 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 0.667 | 0.000 |
| `openai/gpt-6.1-terra` | 0.667 | 0.000 |
| `openai/gpt-6.3-astra` | 0.667 | 0.000 |
| `z-ai/glm-5.4` | 0.667 | 0.000 |
| `thinkingmachines/inkling-2-small` | 0.657 | 0.062 |
| `deepseek/deepseek-v4-pro-0813` | 0.653 | 0.030 |
| `x-ai/grok-4.7` | 0.653 | 0.030 |
| `openai/gpt-6-luna` | 0.640 | 0.037 |
| `qwen/qwen3.8-flash` | 0.640 | 0.037 |
| `openai/gpt-6.2-sol` | 0.627 | 0.037 |
| `thinkingmachines/inkling-2-mini` | 0.607 | 0.068 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.600 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.571 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.067 | 0.149 |

#### `ep-drink-champs-30c9a2d49f13`: Episode 501 w/ Warren Sapp

- Podcast: drink-champs
- Duration: 258.6 min
- Truth ads: 9

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-haiku-4-5-20251001` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 0.988 | 0.026 |
| `google/gemma-4-31b-it` | 0.953 | 0.026 |
| `openai/gpt-6.2-sol` | 0.941 | 0.000 |
| `x-ai/grok-4.7` | 0.929 | 0.128 |
| `qwen/qwen4-35b-a3b` | 0.926 | 0.053 |
| `google/gemini-3.5-flash-lite` | 0.922 | 0.049 |
| `google/gemini-helium` | 0.920 | 0.073 |
| `mistralai/mistral-large-4-0` | 0.917 | 0.033 |
| `nvidia/nemotron-3.5-super-vl` | 0.916 | 0.089 |
| `google/gemini-3.8-flash` | 0.910 | 0.029 |
| `openai/gpt-6.1-terra` | 0.907 | 0.032 |
| `mistralai/mistral-5-flash` | 0.889 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 0.884 | 0.059 |
| `qwen/qwen4-max` | 0.881 | 0.041 |
| `openai/gpt-6-luna` | 0.880 | 0.021 |
| `anthropic/claude-haiku-5.5` | 0.843 | 0.031 |
| `meta/muse-ember-1.1` | 0.843 | 0.031 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.842 | 0.000 |
| `z-ai/glm-5.4` | 0.834 | 0.019 |
| `google/gemma-4-26b-a4b-it` | 0.826 | 0.036 |
| `z-ai/glm-5.3-flash` | 0.796 | 0.067 |
| `thinkingmachines/inkling-2-small` | 0.746 | 0.077 |
| `qwen/qwen3.8-flash` | 0.739 | 0.055 |
| `thinkingmachines/inkling-2-mini` | 0.720 | 0.101 |
| `openai/gpt-6-luna-decisions (decision)` | 0.500 | 0.000 |
| `jev-latest (decision)` | 0.458 | 0.080 |
| `google/gemini-decision-2 (decision)` | 0.364 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.308 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.308 | 0.000 |
| `liquid/d1.3 (decision)` | 0.286 | 0.000 |
| `baseten/bison-1 (decision)` | 0.154 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.029 | 0.064 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.000 | 0.000 |

#### `ep-glt1412515089-373d5ba5007b`: #2496 - Julia Mossbridge

- Podcast: glt1412515089
- Duration: 165.3 min
- Truth ads: 4

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-haiku-5.5` | 1.000 | 0.000 |
| `deepseek/deepseek-v4.1-flash-1214` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 0.914 | 0.078 |
| `openai/gpt-6-luna` | 0.914 | 0.078 |
| `google/gemini-3.5-flash-lite` | 0.893 | 0.107 |
| `openai/gpt-6.1-terra` | 0.886 | 0.064 |
| `thinkingmachines/inkling-2-small` | 0.886 | 0.064 |
| `qwen/qwen3.8-flash` | 0.871 | 0.089 |
| `anthropic/claude-sonnet-5.6` | 0.857 | 0.000 |
| `baseten/bison-1 (decision)` | 0.857 | 0.000 |
| `claude-fable-5-2` | 0.857 | 0.000 |
| `claude-haiku-4-5-20251001` | 0.857 | 0.000 |
| `claude-opus-5-6` | 0.857 | 0.000 |
| `google/gemini-3.8-flash` | 0.857 | 0.000 |
| `google/gemini-4-neon` | 0.857 | 0.000 |
| `google/gemini-helium` | 0.857 | 0.000 |
| `jev-latest (decision)` | 0.857 | 0.000 |
| `meta/muse-ember-1.1` | 0.857 | 0.000 |
| `meta/muse-spark-1.3` | 0.857 | 0.000 |
| `mistralai/mistral-large-4-0` | 0.857 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.857 | 0.000 |
| `openai/gpt-6.2-sol` | 0.857 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.857 | 0.000 |
| `qwen/qwen4-max` | 0.857 | 0.000 |
| `x-ai/grok-4.7` | 0.857 | 0.000 |
| `z-ai/glm-5.3-flash` | 0.857 | 0.000 |
| `z-ai/glm-5.4` | 0.857 | 0.000 |
| `thinkingmachines/inkling-2-mini` | 0.836 | 0.048 |
| `qwen/qwen4-35b-a3b` | 0.814 | 0.059 |
| `mistralai/mistral-5-flash` | 0.793 | 0.059 |
| `nvidia/nemotron-3.5-super-vl` | 0.786 | 0.160 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.762 | 0.135 |
| `google/gemini-decision-2 (decision)` | 0.667 | 0.000 |
| `liquid/d1.3 (decision)` | 0.667 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.667 | 0.000 |
| `google/gemma-4-26b-a4b-it` | 0.594 | 0.158 |
| `cloudflare/clef-2 (decision)` | 0.590 | 0.043 |

#### `ep-it-s-a-thing-e339179dfad6`: SOUP shots - It's a Thing 418

- Podcast: it-s-a-thing
- Duration: 26.7 min
- Truth ads: 2

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-haiku-5.5` | 1.000 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `baseten/bison-1 (decision)` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-haiku-4-5-20251001` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `cloudflare/clef-2 (decision)` | 1.000 | 0.000 |
| `google/gemini-3.8-flash` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `google/gemini-decision-2 (decision)` | 1.000 | 0.000 |
| `google/gemini-helium` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 1.000 | 0.000 |
| `jev-latest (decision)` | 1.000 | 0.000 |
| `liquid/d1.3 (decision)` | 1.000 | 0.000 |
| `meta/muse-ember-1.1` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 1.000 | 0.000 |
| `mistralai/mistral-5-flash` | 1.000 | 0.000 |
| `mistralai/mistral-large-4-0` | 1.000 | 0.000 |
| `openai/gpt-6-luna` | 1.000 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 1.000 | 0.000 |
| `openai/gpt-6.1-terra` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 1.000 | 0.000 |
| `qwen/qwen4-35b-a3b` | 1.000 | 0.000 |
| `qwen/qwen4-max` | 1.000 | 0.000 |
| `z-ai/glm-5.4` | 1.000 | 0.000 |
| `google/gemini-3.5-flash-lite` | 0.960 | 0.089 |
| `qwen/qwen3.8-flash` | 0.960 | 0.089 |
| `thinkingmachines/inkling-2-small` | 0.960 | 0.089 |
| `nvidia/nemotron-3.5-super-vl` | 0.933 | 0.149 |
| `thinkingmachines/inkling-2-mini` | 0.933 | 0.149 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.920 | 0.110 |
| `x-ai/grok-4.7` | 0.920 | 0.110 |
| `google/gemma-4-26b-a4b-it` | 0.900 | 0.224 |
| `openai/gpt-6.2-sol` | 0.880 | 0.110 |
| `z-ai/glm-5.3-flash` | 0.867 | 0.183 |
| `deepseek/deepseek-v4-pro-0813` | 0.827 | 0.167 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.400 | 0.365 |

#### `ep-john-kiriakou-s-dead-drop-5815bfd00dc9`: S3E11 An Enemy Within: The Merchant of Menace

- Podcast: john-kiriakou-s-dead-drop
- Duration: 55.8 min
- Truth ads: 4

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-haiku-5.5` | 1.000 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-haiku-4-5-20251001` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 1.000 | 0.000 |
| `google/gemini-3.5-flash-lite` | 1.000 | 0.000 |
| `google/gemini-3.8-flash` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `google/gemini-helium` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 1.000 | 0.000 |
| `meta/muse-ember-1.1` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `mistralai/mistral-5-flash` | 1.000 | 0.000 |
| `mistralai/mistral-large-4-0` | 1.000 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 1.000 | 0.000 |
| `openai/gpt-6-luna` | 1.000 | 0.000 |
| `openai/gpt-6.1-terra` | 1.000 | 0.000 |
| `openai/gpt-6.2-sol` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `qwen/qwen3.8-flash` | 1.000 | 0.000 |
| `qwen/qwen4-35b-a3b` | 1.000 | 0.000 |
| `qwen/qwen4-max` | 1.000 | 0.000 |
| `thinkingmachines/inkling-2-small` | 1.000 | 0.000 |
| `x-ai/grok-4.7` | 1.000 | 0.000 |
| `z-ai/glm-5.4` | 1.000 | 0.000 |
| `z-ai/glm-5.3-flash` | 0.971 | 0.064 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.956 | 0.061 |
| `google/gemma-4-26b-a4b-it` | 0.933 | 0.061 |
| `thinkingmachines/inkling-2-mini` | 0.933 | 0.149 |
| `cloudflare/clef-2 (decision)` | 0.857 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.857 | 0.000 |
| `liquid/d1.3 (decision)` | 0.857 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.857 | 0.000 |
| `jev-latest (decision)` | 0.814 | 0.059 |
| `baseten/bison-1 (decision)` | 0.750 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.600 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.571 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.526 | 0.200 |

#### `ep-mrballen-podcast-strange-dark-mysterious-stories-ff4fc96fbd7f`: The Other Side of the Wall (PODCAST EXCLUSIVE EPISODE)

- Podcast: mrballen-podcast-strange-dark-mysterious-stories
- Duration: 40.2 min
- Truth ads: 5

| Model | F1 | F1 stdev |
|-------|----|----------|
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `mistralai/mistral-5-flash` | 0.978 | 0.050 |
| `openai/gpt-6.2-sol` | 0.964 | 0.050 |
| `claude-opus-5-6` | 0.960 | 0.089 |
| `meta/muse-ember-1.1` | 0.960 | 0.089 |
| `openai/gpt-6-luna` | 0.927 | 0.041 |
| `qwen/qwen4-max` | 0.923 | 0.120 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.909 | 0.000 |
| `openai/gpt-6.3-astra` | 0.909 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 0.889 | 0.000 |
| `google/gemini-3.5-flash-lite` | 0.889 | 0.000 |
| `google/gemini-3.8-flash` | 0.889 | 0.000 |
| `meta/muse-spark-1.3` | 0.889 | 0.000 |
| `mistralai/mistral-large-4-0` | 0.889 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 0.870 | 0.120 |
| `google/gemini-helium` | 0.860 | 0.129 |
| `nvidia/nemotron-3.5-super-vl` | 0.853 | 0.049 |
| `z-ai/glm-5.3-flash` | 0.853 | 0.049 |
| `qwen/qwen4-35b-a3b` | 0.827 | 0.097 |
| `anthropic/claude-haiku-5.5` | 0.800 | 0.000 |
| `claude-fable-5-2` | 0.800 | 0.000 |
| `claude-haiku-4-5-20251001` | 0.800 | 0.000 |
| `google/gemma-4-31b-it` | 0.800 | 0.000 |
| `thinkingmachines/inkling-2-small` | 0.800 | 0.100 |
| `qwen/qwen3.8-flash` | 0.793 | 0.075 |
| `openai/gpt-6.1-terra` | 0.785 | 0.033 |
| `x-ai/grok-4.7` | 0.785 | 0.033 |
| `z-ai/glm-5.4` | 0.771 | 0.040 |
| `thinkingmachines/inkling-2-mini` | 0.770 | 0.027 |
| `google/gemma-4-26b-a4b-it` | 0.756 | 0.040 |
| `baseten/bison-1 (decision)` | 0.667 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.667 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.667 | 0.000 |
| `liquid/d1.3 (decision)` | 0.667 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.667 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.667 | 0.000 |
| `jev-latest (decision)` | 0.622 | 0.099 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.329 | 0.096 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.286 | 0.000 |

#### `ep-my-brother-my-brother-and-me-690c2661afc2`: MBMBaM 823: Seasonably Effective

- Podcast: my-brother-my-brother-and-me
- Duration: 58.7 min
- Truth ads: 1

| Model | F1 | F1 stdev |
|-------|----|----------|
| `nvidia/nemotron-3.5-super-vl` | 0.867 | 0.183 |
| `meta/muse-spark-1.3` | 0.667 | 0.000 |
| `mistralai/mistral-large-4-0` | 0.633 | 0.217 |
| `openai/gpt-6.1-terra` | 0.600 | 0.091 |
| `google/gemini-3.8-flash` | 0.533 | 0.298 |
| `qwen/qwen4-max` | 0.533 | 0.075 |
| `anthropic/claude-sonnet-5.6` | 0.500 | 0.000 |
| `claude-fable-5-2` | 0.500 | 0.000 |
| `claude-opus-5-6` | 0.500 | 0.000 |
| `google/gemini-4-neon` | 0.500 | 0.000 |
| `openai/gpt-6.2-sol` | 0.500 | 0.000 |
| `openai/gpt-6.3-astra` | 0.500 | 0.000 |
| `z-ai/glm-5.3-flash` | 0.440 | 0.055 |
| `qwen/qwen4-35b-a3b` | 0.407 | 0.060 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.400 | 0.000 |
| `openai/gpt-6-luna` | 0.400 | 0.000 |
| `thinkingmachines/inkling-2-small` | 0.400 | 0.000 |
| `z-ai/glm-5.4` | 0.400 | 0.000 |
| `google/gemini-3.5-flash-lite` | 0.387 | 0.030 |
| `qwen/qwen3.8-flash` | 0.387 | 0.030 |
| `x-ai/grok-4.7` | 0.360 | 0.207 |
| `anthropic/claude-haiku-5.5` | 0.357 | 0.082 |
| `claude-haiku-4-5-20251001` | 0.333 | 0.000 |
| `mistralai/mistral-5-flash` | 0.327 | 0.192 |
| `meta/muse-ember-1.1` | 0.320 | 0.179 |
| `deepseek/deepseek-v4-pro-0813` | 0.307 | 0.174 |
| `google/gemini-helium` | 0.300 | 0.274 |
| `google/gemma-4-26b-a4b-it` | 0.264 | 0.020 |
| `thinkingmachines/inkling-2-mini` | 0.247 | 0.233 |
| `google/gemma-4-31b-it` | 0.147 | 0.202 |
| `baseten/bison-1 (decision)` | 0.000 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.000 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.000 | 0.000 |
| `jev-latest (decision)` | 0.000 | 0.000 |
| `liquid/d1.3 (decision)` | 0.000 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.000 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.000 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.000 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.000 | 0.000 |

#### `ep-on-air-with-dan-and-alex2-574e4f303730`: Ryanair Wants Alcohol Bans, Emirates' $6.8B Record Profit & Buying Spirit Airlines?!

- Podcast: on-air-with-dan-and-alex2
- Duration: 58.1 min
- Truth ads: 2

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-haiku-4-5-20251001` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `cloudflare/clef-2 (decision)` | 1.000 | 0.000 |
| `google/gemini-3.5-flash-lite` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `google/gemini-decision-2 (decision)` | 1.000 | 0.000 |
| `google/gemini-helium` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 1.000 | 0.000 |
| `jev-latest (decision)` | 1.000 | 0.000 |
| `liquid/d1.3 (decision)` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 1.000 | 0.000 |
| `openai/gpt-6.2-sol` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 1.000 | 0.000 |
| `qwen/qwen4-max` | 1.000 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 0.960 | 0.089 |
| `openai/gpt-6-luna` | 0.960 | 0.089 |
| `meta/muse-ember-1.1` | 0.813 | 0.119 |
| `anthropic/claude-haiku-5.5` | 0.800 | 0.000 |
| `baseten/bison-1 (decision)` | 0.800 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 0.800 | 0.000 |
| `mistralai/mistral-5-flash` | 0.800 | 0.000 |
| `mistralai/mistral-large-4-0` | 0.800 | 0.000 |
| `openai/gpt-6.1-terra` | 0.800 | 0.000 |
| `qwen/qwen3.8-flash` | 0.800 | 0.000 |
| `qwen/qwen4-35b-a3b` | 0.800 | 0.000 |
| `thinkingmachines/inkling-2-mini` | 0.800 | 0.000 |
| `thinkingmachines/inkling-2-small` | 0.800 | 0.000 |
| `x-ai/grok-4.7` | 0.800 | 0.000 |
| `z-ai/glm-5.3-flash` | 0.800 | 0.000 |
| `z-ai/glm-5.4` | 0.800 | 0.000 |
| `google/gemini-3.8-flash` | 0.773 | 0.060 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.747 | 0.073 |
| `google/gemma-4-26b-a4b-it` | 0.720 | 0.073 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.720 | 0.073 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.500 | 0.000 |

#### `ep-oxide-and-friends-ce789ff5b62e`: Mechanical Engineering at Oxide [chapter images]

- Podcast: oxide-and-friends
- Duration: 84.5 min
- Truth: no-ads episode

| Model | Result | FP count |
|-------|--------|----------|
| `anthropic/claude-haiku-5.5` | PASS | 0 |
| `anthropic/claude-sonnet-5.6` | PASS | 0 |
| `baseten/bison-1 (decision)` | PASS | 0 |
| `claude-fable-5-2` | PASS | 0 |
| `claude-haiku-4-5-20251001` | PASS | 0 |
| `claude-opus-5-6` | PASS | 0 |
| `cloudflare/clef-2 (decision)` | PASS | 0 |
| `deepseek/deepseek-v4-pro-0813` | PASS | 0 |
| `deepseek/deepseek-v4.1-flash-1214` | PASS | 0 |
| `google/gemini-3.5-flash-lite` | PASS | 0 |
| `google/gemini-3.8-flash` | PASS | 0 |
| `google/gemini-4-neon` | PASS | 0 |
| `google/gemini-decision-2 (decision)` | PASS | 0 |
| `google/gemini-helium` | PASS | 0 |
| `google/gemma-4-26b-a4b-it` | PASS | 0 |
| `google/gemma-4-31b-it` | PASS | 0 |
| `jev-latest (decision)` | PASS | 0 |
| `liquid/d1.3 (decision)` | PASS | 0 |
| `meta/muse-ember-1.1` | PASS | 0 |
| `meta/muse-spark-1.3` | PASS | 0 |
| `microsoft/microsoft-decision-1.1 (decision)` | PASS | 0 |
| `mistralai/mistral-5-flash` | PASS | 0 |
| `mistralai/mistral-large-4-0` | PASS | 0 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | PASS | 0 |
| `nvidia/nemotron-3.5-super-vl` | PASS | 0 |
| `openai/gpt-6-luna` | PASS | 0 |
| `openai/gpt-6-luna-decisions (decision)` | PASS | 0 |
| `openai/gpt-6.1-terra` | PASS | 0 |
| `openai/gpt-6.2-sol` | PASS | 0 |
| `openai/gpt-6.3-astra` | PASS | 0 |
| `perplexity/pplx-decider-v1.2 (decision)` | PASS | 0 |
| `qwen/qwen3.8-flash` | PASS | 0 |
| `qwen/qwen4-35b-a3b` | PASS | 0 |
| `qwen/qwen4-max` | PASS | 0 |
| `thinkingmachines/inkling-2-mini` | PASS | 0 |
| `thinkingmachines/inkling-2-small` | PASS | 0 |
| `x-ai/grok-4.7` | PASS | 0 |
| `z-ai/glm-5.3-flash` | PASS | 0 |
| `z-ai/glm-5.4` | PASS | 0 |

#### `ep-security-now-audio-2850b24903b2`: SN 1077: A Browser AI API? - End of Bug Bounties?

- Podcast: security-now-audio
- Duration: 156.2 min
- Truth ads: 7

| Model | F1 | F1 stdev |
|-------|----|----------|
| `baseten/bison-1 (decision)` | 0.923 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.923 | 0.000 |
| `jev-latest (decision)` | 0.923 | 0.000 |
| `liquid/d1.3 (decision)` | 0.923 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.923 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.923 | 0.000 |
| `claude-opus-5-6` | 0.897 | 0.082 |
| `qwen/qwen4-35b-a3b` | 0.843 | 0.085 |
| `anthropic/claude-haiku-5.5` | 0.827 | 0.060 |
| `google/gemma-4-31b-it` | 0.823 | 0.100 |
| `z-ai/glm-5.3-flash` | 0.823 | 0.100 |
| `claude-haiku-4-5-20251001` | 0.800 | 0.000 |
| `google/gemini-3.5-flash-lite` | 0.800 | 0.000 |
| `meta/muse-spark-1.3` | 0.800 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 0.800 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 0.797 | 0.079 |
| `thinkingmachines/inkling-2-mini` | 0.790 | 0.022 |
| `x-ai/grok-4.7` | 0.790 | 0.022 |
| `anthropic/claude-sonnet-5.6` | 0.787 | 0.082 |
| `claude-fable-5-2` | 0.787 | 0.082 |
| `mistralai/mistral-5-flash` | 0.765 | 0.078 |
| `cloudflare/clef-2 (decision)` | 0.756 | 0.093 |
| `google/gemini-4-neon` | 0.750 | 0.000 |
| `google/gemini-helium` | 0.750 | 0.000 |
| `meta/muse-ember-1.1` | 0.750 | 0.000 |
| `mistralai/mistral-large-4-0` | 0.750 | 0.000 |
| `qwen/qwen4-max` | 0.750 | 0.000 |
| `thinkingmachines/inkling-2-small` | 0.750 | 0.000 |
| `z-ai/glm-5.4` | 0.750 | 0.000 |
| `openai/gpt-6.2-sol` | 0.744 | 0.037 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.741 | 0.020 |
| `qwen/qwen3.8-flash` | 0.733 | 0.037 |
| `openai/gpt-6-luna` | 0.732 | 0.024 |
| `google/gemini-3.8-flash` | 0.717 | 0.046 |
| `openai/gpt-6.1-terra` | 0.715 | 0.020 |
| `openai/gpt-6-luna-decisions (decision)` | 0.714 | 0.000 |
| `openai/gpt-6.3-astra` | 0.706 | 0.000 |
| `google/gemma-4-26b-a4b-it` | 0.667 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.511 | 0.168 |

#### `ep-the-brilliant-idiots-0bb9bf634c8e`: Class Rank

- Podcast: the-brilliant-idiots
- Duration: 119.9 min
- Truth ads: 3

| Model | F1 | F1 stdev |
|-------|----|----------|
| `google/gemini-3.8-flash` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 1.000 | 0.000 |
| `openai/gpt-6.1-terra` | 0.971 | 0.064 |
| `google/gemini-helium` | 0.943 | 0.078 |
| `openai/gpt-6-luna` | 0.914 | 0.078 |
| `qwen/qwen4-35b-a3b` | 0.893 | 0.107 |
| `meta/muse-ember-1.1` | 0.886 | 0.064 |
| `mistralai/mistral-large-4-0` | 0.886 | 0.064 |
| `x-ai/grok-4.7` | 0.886 | 0.064 |
| `z-ai/glm-5.3-flash` | 0.881 | 0.115 |
| `anthropic/claude-haiku-5.5` | 0.857 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 0.857 | 0.000 |
| `claude-fable-5-2` | 0.857 | 0.000 |
| `claude-haiku-4-5-20251001` | 0.857 | 0.000 |
| `claude-opus-5-6` | 0.857 | 0.000 |
| `google/gemini-4-neon` | 0.857 | 0.000 |
| `openai/gpt-6.2-sol` | 0.857 | 0.000 |
| `openai/gpt-6.3-astra` | 0.857 | 0.000 |
| `z-ai/glm-5.4` | 0.857 | 0.000 |
| `thinkingmachines/inkling-2-mini` | 0.836 | 0.120 |
| `mistralai/mistral-5-flash` | 0.836 | 0.048 |
| `thinkingmachines/inkling-2-small` | 0.805 | 0.128 |
| `baseten/bison-1 (decision)` | 0.800 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.800 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.800 | 0.000 |
| `liquid/d1.3 (decision)` | 0.800 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.800 | 0.000 |
| `google/gemma-4-31b-it` | 0.793 | 0.059 |
| `qwen/qwen3.8-flash` | 0.793 | 0.059 |
| `deepseek/deepseek-v4-pro-0813` | 0.776 | 0.195 |
| `google/gemma-4-26b-a4b-it` | 0.717 | 0.046 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.700 | 0.046 |
| `qwen/qwen4-max` | 0.622 | 0.099 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.620 | 0.164 |
| `google/gemini-3.5-flash-lite` | 0.500 | 0.000 |
| `jev-latest (decision)` | 0.500 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.500 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.400 | 0.000 |

#### `ep-the-tim-dillon-show-f62bd5fa1cfe`: 495 - Hantavirus Cruise & iPad Babies

- Podcast: the-tim-dillon-show
- Duration: 80.1 min
- Truth ads: 6

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-haiku-5.5` | 1.000 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-haiku-4-5-20251001` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 1.000 | 0.000 |
| `deepseek/deepseek-v4.1-flash-1214` | 1.000 | 0.000 |
| `google/gemini-3.8-flash` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `google/gemini-helium` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 1.000 | 0.000 |
| `meta/muse-ember-1.1` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `mistralai/mistral-large-4-0` | 1.000 | 0.000 |
| `openai/gpt-6-luna` | 1.000 | 0.000 |
| `openai/gpt-6.1-terra` | 1.000 | 0.000 |
| `openai/gpt-6.2-sol` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `qwen/qwen3.8-flash` | 1.000 | 0.000 |
| `qwen/qwen4-35b-a3b` | 1.000 | 0.000 |
| `qwen/qwen4-max` | 1.000 | 0.000 |
| `thinkingmachines/inkling-2-mini` | 1.000 | 0.000 |
| `thinkingmachines/inkling-2-small` | 1.000 | 0.000 |
| `x-ai/grok-4.7` | 1.000 | 0.000 |
| `z-ai/glm-5.4` | 1.000 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 0.971 | 0.064 |
| `google/gemini-3.5-flash-lite` | 0.956 | 0.061 |
| `z-ai/glm-5.3-flash` | 0.950 | 0.112 |
| `mistralai/mistral-5-flash` | 0.933 | 0.061 |
| `google/gemma-4-26b-a4b-it` | 0.853 | 0.049 |
| `cloudflare/clef-2 (decision)` | 0.286 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.286 | 0.000 |
| `liquid/d1.3 (decision)` | 0.286 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.286 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.286 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.190 | 0.175 |
| `jev-latest (decision)` | 0.171 | 0.156 |
| `baseten/bison-1 (decision)` | 0.000 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.000 | 0.000 |

#### `ep-tosh-show-5f6894439bb6`: My Mom - Emergency Pod

- Podcast: tosh-show
- Duration: 41.4 min
- Truth ads: 4

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-haiku-5.5` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 0.978 | 0.050 |
| `claude-fable-5-2` | 0.956 | 0.061 |
| `z-ai/glm-5.4` | 0.956 | 0.061 |
| `google/gemini-4-neon` | 0.911 | 0.050 |
| `claude-haiku-4-5-20251001` | 0.889 | 0.000 |
| `google/gemini-helium` | 0.889 | 0.000 |
| `meta/muse-ember-1.1` | 0.889 | 0.000 |
| `qwen/qwen4-max` | 0.889 | 0.000 |
| `qwen/qwen4-35b-a3b` | 0.866 | 0.096 |
| `google/gemini-3.8-flash` | 0.857 | 0.000 |
| `jev-latest (decision)` | 0.850 | 0.137 |
| `google/gemma-4-31b-it` | 0.800 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 0.796 | 0.118 |
| `google/gemini-3.5-flash-lite` | 0.787 | 0.142 |
| `thinkingmachines/inkling-2-mini` | 0.773 | 0.060 |
| `baseten/bison-1 (decision)` | 0.750 | 0.000 |
| `cloudflare/clef-2 (decision)` | 0.750 | 0.000 |
| `google/gemini-decision-2 (decision)` | 0.750 | 0.000 |
| `liquid/d1.3 (decision)` | 0.750 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 0.750 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 0.750 | 0.000 |
| `z-ai/glm-5.3-flash` | 0.748 | 0.204 |
| `google/gemma-4-26b-a4b-it` | 0.720 | 0.110 |
| `openai/gpt-6-luna` | 0.705 | 0.170 |
| `microsoft/microsoft-decision-1.1 (decision)` | 0.667 | 0.000 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.614 | 0.154 |
| `openai/gpt-6.2-sol` | 0.614 | 0.154 |
| `qwen/qwen3.8-flash` | 0.614 | 0.154 |
| `meta/muse-spark-1.3` | 0.600 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 0.600 | 0.000 |
| `mistralai/mistral-5-flash` | 0.596 | 0.114 |
| `mistralai/mistral-large-4-0` | 0.589 | 0.024 |
| `openai/gpt-6.1-terra` | 0.578 | 0.030 |
| `openai/gpt-6.3-astra` | 0.545 | 0.000 |
| `thinkingmachines/inkling-2-small` | 0.545 | 0.000 |
| `x-ai/grok-4.7` | 0.545 | 0.000 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.246 | 0.238 |

#### `ep-two-hot-takes-d403ba318094`: Baby Drama! Reddit Stories Ft. Jen Hamilton || Two Hot Takes Podcast

- Podcast: two-hot-takes
- Duration: 116.2 min
- Truth ads: 2

| Model | F1 | F1 stdev |
|-------|----|----------|
| `anthropic/claude-haiku-5.5` | 1.000 | 0.000 |
| `anthropic/claude-sonnet-5.6` | 1.000 | 0.000 |
| `baseten/bison-1 (decision)` | 1.000 | 0.000 |
| `claude-fable-5-2` | 1.000 | 0.000 |
| `claude-haiku-4-5-20251001` | 1.000 | 0.000 |
| `claude-opus-5-6` | 1.000 | 0.000 |
| `cloudflare/clef-2 (decision)` | 1.000 | 0.000 |
| `deepseek/deepseek-v4-pro-0813` | 1.000 | 0.000 |
| `deepseek/deepseek-v4.1-flash-1214` | 1.000 | 0.000 |
| `google/gemini-3.5-flash-lite` | 1.000 | 0.000 |
| `google/gemini-3.8-flash` | 1.000 | 0.000 |
| `google/gemini-4-neon` | 1.000 | 0.000 |
| `google/gemini-decision-2 (decision)` | 1.000 | 0.000 |
| `google/gemini-helium` | 1.000 | 0.000 |
| `google/gemma-4-31b-it` | 1.000 | 0.000 |
| `jev-latest (decision)` | 1.000 | 0.000 |
| `liquid/d1.3 (decision)` | 1.000 | 0.000 |
| `meta/muse-ember-1.1` | 1.000 | 0.000 |
| `meta/muse-spark-1.3` | 1.000 | 0.000 |
| `microsoft/microsoft-decision-1.1 (decision)` | 1.000 | 0.000 |
| `mistralai/mistral-5-flash` | 1.000 | 0.000 |
| `mistralai/mistral-large-4-0` | 1.000 | 0.000 |
| `nvidia/nemotron-3.5-super-vl` | 1.000 | 0.000 |
| `openai/gpt-6-luna` | 1.000 | 0.000 |
| `openai/gpt-6-luna-decisions (decision)` | 1.000 | 0.000 |
| `openai/gpt-6.1-terra` | 1.000 | 0.000 |
| `openai/gpt-6.2-sol` | 1.000 | 0.000 |
| `openai/gpt-6.3-astra` | 1.000 | 0.000 |
| `perplexity/pplx-decider-v1.2 (decision)` | 1.000 | 0.000 |
| `qwen/qwen3.8-flash` | 1.000 | 0.000 |
| `qwen/qwen4-35b-a3b` | 1.000 | 0.000 |
| `qwen/qwen4-max` | 1.000 | 0.000 |
| `thinkingmachines/inkling-2-mini` | 1.000 | 0.000 |
| `thinkingmachines/inkling-2-small` | 1.000 | 0.000 |
| `x-ai/grok-4.7` | 1.000 | 0.000 |
| `z-ai/glm-5.3-flash` | 1.000 | 0.000 |
| `z-ai/glm-5.4` | 1.000 | 0.000 |
| `google/gemma-4-26b-a4b-it` | 0.840 | 0.089 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0.787 | 0.137 |


### Parser stress test

How each model's responses were parsed. Columns are extraction methods in alphabetical order; rows are models sorted by parse-failure rate, cleanest on top. `json_array_direct` is the happy path: a bare JSON array that `json.loads` handles directly. `markdown_code_block` means the triple-backtick fences were stripped first. `json_object_*` means the model wrapped the array in an outer object and the parser had to find the array key. `regex_*` are last-resort recovery paths. A model that needs anything but `json_array_direct` for most calls is fragile: it works today, but a small prompt change can break the parser.

| Model | json_array_direct | json_object_ads_key | json_object_no_ads | json_object_single_ad | json_object_single_ad_truncated | markdown_code_block | parse_failure | regex_json_array |
|---|---|---|---|---|---|---|---|---|
| `anthropic/claude-haiku-5.5` | 39 | 1071 | 0 | 0 | 0 | 0 | 0 | 0 |
| `anthropic/claude-sonnet-5.6` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `claude-fable-5-2` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `claude-haiku-4-5-20251001` | 0 | 0 | 0 | 0 | 0 | 1110 | 0 | 0 |
| `claude-opus-5-6` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `deepseek/deepseek-v4.1-flash-1214` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `google/gemini-3.5-flash-lite` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `google/gemini-4-neon` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `google/gemma-4-26b-a4b-it` | 0 | 1109 | 0 | 0 | 1 | 0 | 0 | 0 |
| `google/gemma-4-31b-it` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `meta/muse-ember-1.1` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `meta/muse-spark-1.3` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `mistralai/mistral-5-flash` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `openai/gpt-6-luna` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `openai/gpt-6.1-terra` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `openai/gpt-6.2-sol` | 0 | 942 | 167 | 1 | 0 | 0 | 0 | 0 |
| `openai/gpt-6.3-astra` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `x-ai/grok-4.7` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `z-ai/glm-5.4` | 0 | 1110 | 0 | 0 | 0 | 0 | 0 | 0 |
| `google/gemini-3.8-flash` | 0 | 1097 | 0 | 0 | 11 | 0 | 1 | 1 |
| `mistralai/mistral-large-4-0` | 0 | 1109 | 0 | 0 | 0 | 0 | 1 | 0 |
| `qwen/qwen4-max` | 0 | 1108 | 0 | 0 | 0 | 0 | 2 | 0 |
| `z-ai/glm-5.3-flash` | 2 | 1060 | 33 | 8 | 2 | 0 | 5 | 0 |
| `qwen/qwen4-35b-a3b` | 0 | 1104 | 0 | 0 | 0 | 0 | 6 | 0 |
| `qwen/qwen3.8-flash` | 0 | 1101 | 0 | 0 | 0 | 0 | 9 | 0 |
| `deepseek/deepseek-v4-pro-0813` | 0 | 1098 | 0 | 0 | 0 | 0 | 12 | 0 |
| `nvidia/nemotron-3.5-super-vl` | 0 | 1097 | 0 | 0 | 1 | 0 | 12 | 0 |
| `thinkingmachines/inkling-2-small` | 0 | 1094 | 0 | 0 | 0 | 0 | 16 | 0 |
| `google/gemini-helium` | 0 | 1082 | 0 | 0 | 3 | 0 | 25 | 0 |
| `thinkingmachines/inkling-2-mini` | 0 | 1019 | 0 | 0 | 0 | 0 | 91 | 0 |
| `nvidia/nemotron-3.5-lightning (free variant available)` | 0 | 821 | 1 | 0 | 1 | 0 | 287 | 0 |

### Deprecated Models

Historical data preserved; excluded from headline rankings.

- `anthropic/claude-fable-5.2`: F1 0.908, cost $0.9581/ep
- `anthropic/claude-opus-5.6`: F1 0.896, cost $0.5266/ep
- `nvidia/nemotron-3.5-lightning:free`: F1 0.000, cost $0.0000/ep (!) truncated 68%

## Methodology

Settings for reproducing this run. The benchmark sends the same prompts MinusPod sends in production (same system prompt, sponsor list, and windowing), so the F1 numbers apply to production accuracy decisions. Cost is recomputed at report time from token counts against the active pricing snapshot, so all rows compare at the same prices.

- Trials per (model, episode): **5**, temperature 0.0
- max_tokens: 4096 (matches MinusPod production). Rows flagged `max_tokens N` had their cut-off calls rerun at N
- response_format: json_object (with prompt-injection fallback when provider rejects native). In json_object mode chat models also get production's list instruction, which asks for the array under an `ads` key
- Window size: 10 min, overlap: 3 min (imported from MinusPod's create_windows)
- Pricing snapshot: 2026-12-22T20:31:15.372341Z
- Corpus episodes: 19

## Transcript source

`segments.json` for every corpus episode is pulled byte-exact from the source MinusPod instance's `original-segments` endpoint. faster-whisper generated the transcript inside that instance, not the benchmark. Whisper model choice and decoding params affect the transcript, which caps what every benchmarked LLM can find.

**Whisper config:**

| Setting | Value |
|---|---|
| Model | `large-v3` |
| Backend | local (faster-whisper, CUDA GPU) |
| Compute type | `auto` (resolves to `float16` on CUDA) |
| Language | `en` (forced English, not auto-detect) |
| VAD gap detection | on (start 3.0s / mid 8.0s / tail 3.0s) |

**`model.transcribe()` invocation** (`src/transcriber.py` as of corpus transcription, before 2.96.0):

```python
WhisperModel(model_size="large-v3", device="cuda", compute_type="auto")
model.transcribe(
    audio,
    language="en",
    initial_prompt=<podcast name + SEED_SPONSORS vocabulary>,
    beam_size=5,
    batch_size=<adaptive: 16/12/8/4 by episode length>,
    word_timestamps=True,
    vad_filter=True,
    vad_parameters={"min_silence_duration_ms": 1000, "speech_pad_ms": 600, "threshold": 0.3},
)
```

The `initial_prompt` seeded a sponsor vocabulary so Whisper spelled sponsors consistently (`Athletic Greens` rather than `AG1`, `ExpressVPN` rather than `express vpn`). This biased the transcript and therefore what every benchmarked LLM is scored against. 2.96.0 removed the prompt because it dropped 7-17% of each episode's speech on the batched pipeline; the corpus has not been re-transcribed without it.

**Sponsor vocabulary** (254 canonical sponsors, 44 of them with explicit alias spellings totaling 48 aliases; from `src/utils/constants.py` `SEED_SPONSORS`).

| Sponsor | Aliases | Category | Sponsor | Aliases | Category |
|---|---|---|---|---|---|
| 1Password | `One Password` | tech | MacPaw | `CleanMyMac` | tech |
| Acorns | - | finance | Magic Mind | - | beverage |
| ADT | - | home | Magic Spoon | - | food |
| Affirm | - | finance_fintech | Mailchimp | - | tech_software_saas |
| Airbnb | - | travel_hospitality | Manscaped | - | personal |
| Airtable | - | tech_software_saas | MasterClass | `Master Class` | education |
| Alani Nu | - | food_beverage_nutrition | McDonald's | - | food_beverage_nutrition |
| Allbirds | - | ecommerce_retail_dtc | Mercury | - | finance_fintech |
| Alo Yoga | - | ecommerce_retail_dtc | Meter | - | b2b_startup |
| Amazon | - | retail | Midjourney | - | tech_software_saas |
| Anthropic | - | tech_software_saas | Mint Mobile | `MintMobile` | telecom |
| Apple TV+ | - | media_streaming | Miro | - | tech |
| Asana | - | tech_software_saas | Momentous | - | mental_health_wellness |
| AT&T | - | telecom | Monarch Money | - | finance |
| Athletic Brewing | - | beverage | Monday.com | `Monday` | tech |
| Athletic Greens | `AG1`, `AG One` | health | Native | - | personal |
| Audible | - | entertainment | NerdWallet | - | finance_fintech |
| Aura | - | tech | Netflix | - | media_streaming |
| Babbel | - | education | NetSuite | `Net Suite` | tech |
| BetMGM | `Bet MGM` | gambling | Noom | - | mental_health_wellness |
| BetterHelp | `Better Help` | health | NordVPN | `Nord VPN` | vpn |
| Betterment | - | finance | Notion | - | tech |
| Bill.com | - | finance_fintech | Nutrafol | - | health |
| Birchbox | - | ecommerce_retail_dtc | Okta | - | tech_software_saas |
| Bitwarden | `Bit Warden` | tech | OLIPOP | - | food_beverage_nutrition |
| Blinkist | - | education | OneSkin | `One Skin` | personal |
| Bloom Nutrition | - | food_beverage_nutrition | OpenAI | - | tech_software_saas |
| Blue Apron | - | food | Outdoor Voices | - | ecommerce_retail_dtc |
| Bombas | - | apparel | OutSystems | - | tech |
| Booking.com | - | travel_hospitality | PagerDuty | - | b2b_startup |
| Bose | - | electronics | Paramount+ | - | media_streaming |
| Brex | - | finance_fintech | Patreon | - | tech_software_saas |
| Brilliant | - | tech_software_saas | Perplexity | - | tech_software_saas |
| Brooklinen | - | home | Plaid | - | finance_fintech |
| Butcher Box | `ButcherBox` | food | PolicyGenius | `Policy Genius` | finance |
| CacheFly | - | tech | Poppi | - | food_beverage_nutrition |
| Caesars Sportsbook | - | gaming_sports_betting | Poshmark | - | ecommerce_retail_dtc |
| Calm | - | health | Progressive | - | finance |
| Canva | - | tech | Public.com | - | finance_fintech |
| Capital One | - | finance | Pura | - | home_security |
| Care/of | `Care of`, `Careof` | health | Purple | - | home |
| CarMax | `Car Max` | auto | QuickBooks | - | finance_fintech |
| Carvana | - | auto | Quince | - | apparel |
| Casper | - | home | Quip | - | personal |
| Cerebral | - | mental_health_wellness | Ramp | - | finance_fintech |
| Chime | - | finance_fintech | Raycon | - | electronics |
| ClickUp | - | tech_software_saas | Retool | - | tech_software_saas |
| Cloudflare | - | tech_software_saas | Ring | - | home |
| Coinbase | - | finance_fintech | Rippling | - | b2b_startup |
| Comcast | - | telecom | Ritual | - | health |
| Cozy Earth | - | home | Ro | - | mental_health_wellness |
| Credit Karma | - | finance | Robinhood | - | finance_fintech |
| CrowdStrike | - | tech_software_saas | Rocket Lawyer | - | insurance_legal |
| Cursor | - | tech_software_saas | Rocket Money | `RocketMoney`, `Truebill` | finance |
| Databricks | - | tech_software_saas | Roman | - | health |
| Datadog | - | tech_software_saas | Rosetta Stone | - | education |
| Deel | - | business | Rothy's | - | ecommerce_retail_dtc |
| DeleteMe | `Delete Me` | tech | Saatva | - | ecommerce_retail_dtc |
| Disney+ | - | media_streaming | Salesforce | - | tech_software_saas |
| DocuSign | - | tech_software_saas | SeatGeek | - | gaming_sports_betting |
| Dollar Shave Club | `DSC` | personal | Seed | - | health |
| DoorDash | `Door Dash` | food | SendGrid | - | tech_software_saas |
| DraftKings | `Draft Kings` | gambling | ServiceNow | - | tech_software_saas |
| Duolingo | - | tech_software_saas | Shein | - | ecommerce_retail_dtc |
| eBay Motors | - | auto | Shopify | - | tech |
| Eight Sleep | - | mental_health_wellness | SimpliSafe | `Simpli Safe` | home |
| ElevenLabs | - | tech_software_saas | SiriusXM | - | media_streaming |
| ESPN Bet | - | gaming_sports_betting | Skillshare | - | tech_software_saas |
| Everlane | - | ecommerce_retail_dtc | SKIMS | - | ecommerce_retail_dtc |
| EveryPlate | - | food_beverage_nutrition | Skyscanner | - | travel_hospitality |
| Expedia | - | travel_hospitality | Slack | - | tech_software_saas |
| ExpressVPN | `Express VPN` | vpn | Snowflake | - | tech_software_saas |
| FabFitFun | - | ecommerce_retail_dtc | SoFi | - | finance |
| Factor | - | food | Spaceship | - | tech |
| FanDuel | `Fan Duel` | gambling | Splunk | - | b2b_startup |
| Figma | - | tech_software_saas | Spotify | - | media_streaming |
| Ford | - | auto | Squarespace | `Square Space` | tech |
| Framer | - | tech | Stamps.com | `Stamps` | business |
| FreshBooks | - | finance_fintech | Starbucks | - | food_beverage_nutrition |
| Function Health | - | mental_health_wellness | State Farm | - | finance |
| Function of Beauty | - | personal | Stitch Fix | - | ecommerce_retail_dtc |
| Gametime | `Game Time` | entertainment | StockX | - | ecommerce_retail_dtc |
| Geico | - | finance | Stripe | - | finance_fintech |
| GitHub | - | tech_software_saas | StubHub | - | gaming_sports_betting |
| GitHub Copilot | - | tech_software_saas | Substack | - | tech_software_saas |
| GOAT | - | ecommerce_retail_dtc | T-Mobile | `TMobile` | telecom |
| GoodRx | `Good Rx` | health | Talkspace | - | mental_health_wellness |
| Gopuff | - | ecommerce_retail_dtc | Temu | - | ecommerce_retail_dtc |
| Grammarly | - | tech | Ten Thousand | - | ecommerce_retail_dtc |
| Green Chef | `GreenChef` | food | Thinkst Canary | - | tech |
| Grubhub | `Grub Hub` | food | Thorne | - | mental_health_wellness |
| Gusto | - | b2b_startup | ThreatLocker | - | tech |
| Harry's | `Harrys` | personal | ThredUp | - | ecommerce_retail_dtc |
| HBO Max | - | media_streaming | Thrive Market | - | food |
| Headspace | `Head Space` | health | Toyota | - | auto |
| Helix Sleep | `Helix` | home | Transparent Labs | - | food_beverage_nutrition |
| HelloFresh | `Hello Fresh` | food | Turo | - | automotive_transport |
| Hers | - | health | Twilio | - | tech_software_saas |
| Hims | - | health | Uber | - | automotive_transport |
| Honeylove | `Honey Love` | apparel | Uber Eats | `UberEats` | food |
| Hopper | - | travel_hospitality | UnitedHealth Group | - | finance_fintech |
| HubSpot | `Hub Spot` | tech | Vanta | - | tech |
| Huel | - | food_beverage_nutrition | Veeam | - | tech |
| Hyundai | - | auto | Vercel | - | tech_software_saas |
| iHeartRadio | - | media_streaming | Verizon | - | telecom |
| Imperfect Foods | - | food_beverage_nutrition | Visible | - | telecom |
| Incogni | - | tech | Vrbo | - | travel_hospitality |
| Indeed | - | jobs | Vuori | - | ecommerce_retail_dtc |
| Inside Tracker | - | mental_health_wellness | Warby Parker | - | ecommerce_retail_dtc |
| Instacart | - | food | Wayfair | - | ecommerce_retail_dtc |
| Intuit | - | finance_fintech | Waymo | - | automotive_transport |
| Joovv | - | mental_health_wellness | Wealthfront | - | finance |
| Kayak | - | travel_hospitality | WebBank | - | finance_fintech |
| Klarna | - | finance_fintech | Webflow | - | b2b_startup |
| Klaviyo | - | tech_software_saas | WhatsApp | - | tech |
| LegalZoom | - | insurance_legal | WHOOP | - | mental_health_wellness |
| Lemonade | - | finance | Workday | - | tech_software_saas |
| Levels | - | mental_health_wellness | Xero | - | finance_fintech |
| Liberty Mutual | - | finance | YouTube | - | media_streaming |
| Lime | - | automotive_transport | YouTube TV | - | media_streaming |
| Linear | - | tech_software_saas | Zapier | - | tech |
| LinkedIn | `LinkedIn Jobs` | jobs | Zendesk | - | tech_software_saas |
| Liquid IV | `Liquid I.V.` | health | ZipRecruiter | `Zip Recruiter` | jobs |
| LMNT | `Element` | health | ZocDoc | `Zoc Doc` | health |
| Loom | - | tech_software_saas | Zoom | - | tech_software_saas |
| Lululemon | - | ecommerce_retail_dtc | Zscaler | - | tech |
| Lyft | - | automotive_transport | Zyn | `ZYN`, `Zinn` | tobacco_nicotine |

**Mishearing corrections** (174 entries, from `src/utils/constants.py` `SPONSOR_ALIASES`). Applied after transcription to normalize Whisper output toward the canonical sponsor name. Unlike the `aliases` column above, which lists intentional alternative spellings (e.g. `AG1` vs `Athletic Greens`), these entries are mostly Whisper mishearings (e.g. `a firm` -> `Affirm`, `xerox` -> `Xero`).

| Heard as | Normalized to | Heard as | Normalized to | Heard as | Normalized to |
|---|---|---|---|---|---|
| `1 password` | 1Password | `good-rx` | GoodRx | `patron` | Patreon |
| `8 sleep` | Eight Sleep | `green chef` | Green Chef | `pay tree on` | Patreon |
| `8-sleep` | Eight Sleep | `green-chef` | Green Chef | `perplexity ai` | Perplexity |
| `a firm` | Affirm | `greenchef` | Green Chef | `perplexity-ai` | Perplexity |
| `a g one` | Athletic Greens | `grub hub` | Grubhub | `policy genius` | PolicyGenius |
| `ag 1` | Athletic Greens | `grub-hub` | Grubhub | `policy-genius` | PolicyGenius |
| `ag one` | Athletic Greens | `harrys` | Harry's | `pyura` | Pura |
| `ag1` | Athletic Greens | `head space` | Headspace | `ray con` | Raycon |
| `athlean x` | Athlean-X | `head-space` | Headspace | `ray-con` | Raycon |
| `athlean-x` | Athlean-X | `hello fresh` | HelloFresh | `re tool` | Retool |
| `athletic greens one` | Athletic Greens | `hello-fresh` | HelloFresh | `ro gain` | Rogaine |
| `athleticgreens` | Athletic Greens | `him's` | Hims | `ro-gaine` | Rogaine |
| `bet mgm` | BetMGM | `hims & hers` | Hims & Hers | `rocket money` | Rocket Money |
| `bet-mgm` | BetMGM | `hims and hers` | Hims & Hers | `rocket-money` | Rocket Money |
| `better help` | BetterHelp | `honey love` | Honeylove | `rocketlawyer` | Rocket Lawyer |
| `better-help` | BetterHelp | `honey-love` | Honeylove | `rocketmoney` | Rocket Money |
| `birch box` | Birchbox | `honeylove` | Honeylove | `rocketmortgage` | Rocket Mortgage |
| `birch-box` | Birchbox | `hub spot` | HubSpot | `seat geek` | SeatGeek |
| `bit warden` | Bitwarden | `hub-spot` | HubSpot | `seat-geek` | SeatGeek |
| `bit-warden` | Bitwarden | `hubs pot` | HubSpot | `shop a fly` | Shopify |
| `blueapron` | Blue Apron | `imperfect foods` | Imperfect Foods | `shop fly` | Shopify |
| `brecks` | Brex | `imperfectfoods` | Imperfect Foods | `shop ify` | Shopify |
| `butcher box` | Butcher Box | `insta cart` | Instacart | `simpli safe` | SimpliSafe |
| `butcher-box` | Butcher Box | `insta-cart` | Instacart | `simpli-safe` | SimpliSafe |
| `butcherbox` | Butcher Box | `l m n t` | LMNT | `simply safe` | SimpliSafe |
| `car max` | CarMax | `legal zoom` | LegalZoom | `sky scanner` | Skyscanner |
| `car-max` | CarMax | `legal-zoom` | LegalZoom | `sky-scanner` | Skyscanner |
| `cloud flare` | Cloudflare | `legalzoom` | LegalZoom | `so fi` | SoFi |
| `cloud-flare` | Cloudflare | `liquid i v` | Liquid IV | `so-fi` | SoFi |
| `co pilot` | GitHub Copilot | `liquid i.v.` | Liquid IV | `square space` | Squarespace |
| `co-pilot` | GitHub Copilot | `liquid iv` | Liquid IV | `square-space` | Squarespace |
| `copilot` | GitHub Copilot | `liquidiv` | Liquid IV | `stamp dot com` | Stamps.com |
| `creditkarma` | Credit Karma | `magic mind` | Magic Mind | `stitch fix` | Stitch Fix |
| `delete me` | DeleteMe | `magic spoon` | Magic Spoon | `stitch-fix` | Stitch Fix |
| `delete-me` | DeleteMe | `magicmind` | Magic Mind | `stitchfix` | Stitch Fix |
| `dollarshaveclub` | Dollar Shave Club | `magicspoon` | Magic Spoon | `stub hub` | StubHub |
| `door dash` | DoorDash | `master class` | MasterClass | `stub-hub` | StubHub |
| `door-dash` | DoorDash | `master-class` | MasterClass | `sub stack` | Substack |
| `draft kings` | DraftKings | `mercury bank` | Mercury | `sub-stack` | Substack |
| `draft-kings` | DraftKings | `mercury-bank` | Mercury | `thrive market` | Thrive Market |
| `eight-sleep` | Eight Sleep | `mint mobile` | Mint Mobile | `thrivemarket` | Thrive Market |
| `eightsleep` | Eight Sleep | `mint-mobile` | Mint Mobile | `transparent labs` | Transparent Labs |
| `element` | LMNT | `mintmobile` | Mint Mobile | `transparentlabs` | Transparent Labs |
| `every plate` | EveryPlate | `monarch money` | Monarch Money | `uber eats` | Uber Eats |
| `every-plate` | EveryPlate | `monarch-money` | Monarch Money | `uber-eats` | Uber Eats |
| `express vpn` | ExpressVPN | `monarchmoney` | Monarch Money | `ubereats` | Uber Eats |
| `express-vpn` | ExpressVPN | `my protein` | Myprotein | `ver cell` | Vercel |
| `fab fit fun` | FabFitFun | `my ro` | Miro | `ver sel` | Vercel |
| `fab-fit-fun` | FabFitFun | `myprotein` | Myprotein | `wealth front` | Wealthfront |
| `fan duel` | FanDuel | `net suite` | NetSuite | `wealth-front` | Wealthfront |
| `fan-duel` | FanDuel | `net-suite` | NetSuite | `woop` | Whoop |
| `game time` | Gametime | `nord vpn` | NordVPN | `xerox` | Xero |
| `game-time` | Gametime | `nord-vpn` | NordVPN | `zero` | Xero |
| `gametime` | Gametime | `one password` | 1Password | `zip recruiter` | ZipRecruiter |
| `github-copilot` | GitHub Copilot | `one skin` | OneSkin | `zip-recruiter` | ZipRecruiter |
| `go puff` | Gopuff | `one-password` | 1Password | `zoc doc` | ZocDoc |
| `go-puff` | Gopuff | `one-skin` | OneSkin | `zoc-doc` | ZocDoc |
| `good rx` | GoodRx | `p ninety x` | P90X | `zock doc` | ZocDoc |

## Run Metadata

- Report generated: 2026-12-23T19:12:34Z
- Unique work units (current state, last-write-wins after retries): 46530
- Raw rows in calls.jsonl: 50489 (3959 superseded by later retries; kept for audit)
- Successful: 45303
- Failed: 1227
- Lifetime list-price cost (sum of at-runtime costs, includes superseded rows): $562.3200
- Lifetime tokens (same basis): 379,548,424 in + 67,859,216 out = 447,407,640
- Note: every input token is priced at list rate. Providers that cache repeated prompts bill less, and the harness does not record cache hits, so a real invoice will come in under the figure above.
- Active pricing snapshot: 2026-12-22T20:31:15.372341Z
- Addressing mode: timestamps
- System prompt: live (sha256:88314b21)
