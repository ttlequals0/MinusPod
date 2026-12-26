"""Accuracy + JSON compliance metrics for benchmark calls."""
from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field

from utils.time import overlap_seconds


EXACT_METHOD_SCORES: dict[str, float] = {
    "json_array_direct": 1.0,
    "json_object_segments_key": 0.85,
    "json_object_single_ad": 0.7,
    "json_object_no_ads": 1.0,
    "markdown_code_block": 0.6,
    "regex_json_array": 0.4,
    "bracket_fallback": 0.2,
    # Synthetic method for a clean ID-addressing parse (runner._parse_id_response);
    # scored like the cleanest timestamp-mode parse since the JSON-wrapping detail
    # is not exposed and re-parsing to recover it is not worth it.
    "segment_id_direct": 1.0,
}

PREFIX_METHOD_SCORES: tuple[tuple[str, float], ...] = (
    ("json_object_window_", 0.85),
    ("json_object_", 0.85),
)


@dataclass
class Match:
    pred_index: int
    truth_index: int
    iou: float


@dataclass
class AccuracyResult:
    iou_threshold: float
    true_positives: int
    false_positives: int
    false_negatives: int
    matches: list[Match]

    @property
    def precision(self) -> float:
        denom = self.true_positives + self.false_positives
        return self.true_positives / denom if denom else 0.0

    @property
    def recall(self) -> float:
        denom = self.true_positives + self.false_negatives
        return self.true_positives / denom if denom else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) > 0 else 0.0

    def fbeta(self, beta: float) -> float:
        """F-beta. beta<1 weights precision over recall (beta=0.5 -> precision 2x)."""
        p, r = self.precision, self.recall
        b2 = beta * beta
        denom = b2 * p + r
        return (1 + b2) * p * r / denom if denom > 0 else 0.0


@dataclass
class BoundaryError:
    start_mae: float
    end_mae: float
    # Mean signed error, predicted minus truth. Negative start / positive end
    # means the cut extends beyond the ad into surrounding content.
    start_bias: float
    end_bias: float


@dataclass
class NoAdResult:
    false_positive_count: int
    hallucinated_window_fraction: float
    passed: bool


def iou(a: tuple[float, float], b: tuple[float, float]) -> float:
    overlap = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    if overlap == 0:
        return 0.0
    union = max(a[1], b[1]) - min(a[0], b[0])
    return overlap / union if union > 0 else 0.0


CANONICAL_GAP_SECONDS = 15.0


def canonicalize_spans(
    spans: list[tuple[float, float]], *, gap: float = CANONICAL_GAP_SECONDS
) -> list[tuple[float, float]]:
    """Merge spans separated by less than `gap` seconds (one span = one contiguous ad break), for
    predictions and truths alike."""
    if not spans:
        return []
    ordered = sorted(spans)
    out = [ordered[0]]
    for s, e in ordered[1:]:
        if s - out[-1][1] < gap:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def canonicalize_ads(
    ads: list[dict], *, gap: float = CANONICAL_GAP_SECONDS
) -> list[dict]:
    """Dict-level merge on start/end so ads stay aligned with their spans."""
    if not ads:
        return []
    ordered = sorted((dict(a) for a in ads),
                     key=lambda a: (a["start"], a["end"]))
    out = [ordered[0]]
    for a in ordered[1:]:
        cur = out[-1]
        if a["start"] - cur["end"] < gap:
            cur["end"] = max(cur["end"], a["end"])
            ca, cb = cur.get("confidence"), a.get("confidence")
            if isinstance(cb, (int, float)) and (
                    not isinstance(ca, (int, float)) or cb > ca):
                cur["confidence"] = cb
        else:
            out.append(a)
    return out


def match_predictions(
    predictions: list[tuple[float, float]],
    truths: list[tuple[float, float]],
    *,
    threshold: float,
) -> AccuracyResult:
    # Greedy one-to-one IoU matching on raw spans; the scoring path
    # canonicalizes both sides first (canonicalize_spans/canonicalize_ads).
    pairs: list[tuple[float, int, int]] = []
    for pi, p in enumerate(predictions):
        for ti, t in enumerate(truths):
            score = iou(p, t)
            if score >= threshold:
                pairs.append((score, pi, ti))

    pairs.sort(key=lambda x: x[0], reverse=True)
    used_pred: set[int] = set()
    used_truth: set[int] = set()
    matches: list[Match] = []
    for score, pi, ti in pairs:
        if pi in used_pred or ti in used_truth:
            continue
        used_pred.add(pi)
        used_truth.add(ti)
        matches.append(Match(pred_index=pi, truth_index=ti, iou=score))

    tp = len(matches)
    fp = len(predictions) - tp
    fn = len(truths) - tp
    return AccuracyResult(iou_threshold=threshold, true_positives=tp, false_positives=fp, false_negatives=fn, matches=matches)


def boundary_error(
    predictions: list[tuple[float, float]],
    truths: list[tuple[float, float]],
    matches: list[Match],
) -> BoundaryError | None:
    if not matches:
        return None
    start_deltas = [predictions[m.pred_index][0] - truths[m.truth_index][0] for m in matches]
    end_deltas = [predictions[m.pred_index][1] - truths[m.truth_index][1] for m in matches]
    return BoundaryError(
        start_mae=statistics.fmean(abs(d) for d in start_deltas),
        end_mae=statistics.fmean(abs(d) for d in end_deltas),
        start_bias=statistics.fmean(start_deltas),
        end_bias=statistics.fmean(end_deltas),
    )


def no_ad_score(per_window_predictions: list[list[tuple[float, float]]]) -> NoAdResult:
    fp_count = sum(len(w) for w in per_window_predictions)
    non_empty = sum(1 for w in per_window_predictions if w)
    fraction = non_empty / len(per_window_predictions) if per_window_predictions else 0.0
    return NoAdResult(false_positive_count=fp_count, hallucinated_window_fraction=fraction, passed=(fp_count == 0))


# The shape production's json_object list instruction asks for.
ENVELOPE_METHOD = "json_object_ads_key"

# Valid JSON wrapped in a markdown code fence.
FENCED_METHOD = "markdown_code_block"

# A whole response that is one fenced block: optional "json" tag, closing fence last.
_WHOLE_FENCE_RE = re.compile(r"\A\s*```(?:json)?[ \t]*\n?(.*?)\s*```\s*\Z", re.DOTALL)


def refine_extraction_method(extraction_method: str | None, response_text: str | None) -> str | None:
    """Label a fenced JSON object as a fence, not as a regex rescue.

    The app's parser only recognises a fence around a bare array. A fenced
    ``{"ads": [...]}``, the shape the json_object instruction asks for, falls through to
    its array scan and comes back as ``regex_json_array``, the label for JSON dug out of
    surrounding prose. When the whole response is one fenced block of valid JSON, the
    response was clean apart from the fence.
    """
    if extraction_method != "regex_json_array" or not response_text:
        return extraction_method
    match = _WHOLE_FENCE_RE.match(response_text)
    if not match:
        return extraction_method
    try:
        json.loads(match.group(1))
    except ValueError:
        return extraction_method
    return FENCED_METHOD


def compliance_score(extraction_method: str | None, *, envelope_requested: bool = False) -> float:
    """Score how cleanly a response parsed.

    ``envelope_requested`` marks a call that carried production's json_object list
    instruction. There ``{"ads": [...]}`` is the requested shape and scores 1.0; without
    the instruction the same wrapper is a deviation from the bare array the prompt asks for.
    """
    if extraction_method is None:
        return 0.0
    if envelope_requested and extraction_method == ENVELOPE_METHOD:
        return 1.0
    if extraction_method in EXACT_METHOD_SCORES:
        return EXACT_METHOD_SCORES[extraction_method]
    for prefix, score in PREFIX_METHOD_SCORES:
        if extraction_method.startswith(prefix):
            return score
    return 0.5


@dataclass
class SchemaViolations:
    missing_required: int = 0
    wrong_type: int = 0
    extra_keys: int = 0
    out_of_range: int = 0
    extra_key_names: list[str] = field(default_factory=list)
    # Ads carrying a usable segment category, and ads carrying none. Counted
    # separately from missing_required: an ad with no category is still a
    # usable detection, it just stays uncategorized.
    category_present: int = 0
    category_missing: int = 0


REQUIRED_AD_KEYS = ("start", "end")


def _production_known_keys() -> tuple[str, ...]:
    """Mirror the production parser's known-field set so the benchmark's
    schema_audit doesn't penalize models for emitting fields the live app accepts.
    """
    extras: set[str] = set()
    try:
        from utils.constants import STRUCTURAL_FIELDS, SPONSOR_PRIORITY_FIELDS  # type: ignore[import-not-found]
        extras |= {k.lower() for k in STRUCTURAL_FIELDS}
        extras |= {k.lower() for k in SPONSOR_PRIORITY_FIELDS}
    except Exception:
        pass
    return tuple(extras)


KNOWN_OPTIONAL_KEYS = (
    "confidence", "reason", "advertiser", "description",
    "continues_from_previous", "continues_in_next",
    "start_time", "end_time", "text",
    # The prompt asks for this one, so emitting it is compliance, not an
    # extra key. It was scored as a violation before, which penalized the
    # models that did what they were told.
    "category",
) + _production_known_keys()


def _fallback_categories() -> tuple[str, ...]:
    """Production's vocabulary, or a copy of it when config is not importable."""
    try:
        from config import SEGMENT_CATEGORIES  # type: ignore[import-not-found]
        return tuple(SEGMENT_CATEGORIES)
    except Exception:
        return ("sponsor", "cross_promo", "self_promo", "interaction",
                "intro", "outro", "recap")


def _fallback_resolve_category(ad: dict):
    value = ad.get("category")
    if isinstance(value, str) and value.strip().lower() in _fallback_categories():
        return value.strip().lower()
    return None


# Resolved once at import: which resolver scored the run. Without this the
# compliance figures differ silently between an environment that can import the
# app and one that cannot.
try:
    from ad_detector.prompts import resolve_ad_category as _resolve_category  # type: ignore[import-not-found]
    CATEGORY_RESOLVER = "production"
except Exception:
    _resolve_category = _fallback_resolve_category
    CATEGORY_RESOLVER = "fallback"


def schema_audit(parsed_ads: list[dict]) -> SchemaViolations:
    v = SchemaViolations()
    extras: set[str] = set()
    for ad in parsed_ads:
        if _resolve_category(ad):
            v.category_present += 1
        else:
            v.category_missing += 1
        for req in REQUIRED_AD_KEYS:
            if req not in ad and f"{req}_time" not in ad:
                v.missing_required += 1
        for key, val in ad.items():
            if key in REQUIRED_AD_KEYS or key.endswith("_time"):
                if not isinstance(val, (int, float)):
                    v.wrong_type += 1
                elif val < 0:
                    v.out_of_range += 1
            elif key == "confidence":
                if not isinstance(val, (int, float)) or not 0 <= val <= 1:
                    v.wrong_type += 1
            elif key not in KNOWN_OPTIONAL_KEYS:
                v.extra_keys += 1
                extras.add(key)
    v.extra_key_names = sorted(extras)
    return v


def trial_stdev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    return statistics.stdev(values)


Span = tuple[float, float]


@dataclass
class SecondsScore:
    duration: float
    truth_seconds: float
    cut_seconds: float
    overlap_seconds: float
    false_cut_seconds: float
    missed_seconds: float
    precision: float | None
    recall: float | None
    no_ad_correct: bool


def union_spans(spans: list[Span], *, lo: float = 0.0, hi: float | None = None) -> list[Span]:
    """Clip spans to [lo, hi], drop empties, merge overlaps; result is sorted and disjoint."""
    clipped = [(max(s, lo), e if hi is None else min(e, hi)) for s, e in spans]
    return canonicalize_spans([(s, e) for s, e in clipped if e > s], gap=0)


def span_seconds(spans: list[Span]) -> float:
    return sum(e - s for s, e in spans)


def intersect_seconds(a: list[Span], b: list[Span]) -> float:
    """Seconds shared by two sorted, disjoint span lists."""
    i = j = 0
    total = 0.0
    while i < len(a) and j < len(b):
        total += overlap_seconds(*a[i], *b[j])
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def seconds_ratio(num: float, den: float) -> float | None:
    return num / den if den > 0 else None


def score_seconds(
    predicted: list[Span],
    truth: list[Span],
    duration: float,
) -> SecondsScore:
    """Score cut seconds against truth seconds for one episode, each side unioned first.

    Empty side: precision or recall is None when its denominator is empty; no cuts and no truth sets no_ad_correct.
    """
    cut = union_spans(predicted, hi=duration)
    ref = union_spans(truth, hi=duration)
    cut_s, ref_s = span_seconds(cut), span_seconds(ref)
    overlap = intersect_seconds(cut, ref)
    return SecondsScore(
        duration=duration,
        truth_seconds=ref_s,
        cut_seconds=cut_s,
        overlap_seconds=overlap,
        false_cut_seconds=cut_s - overlap,
        missed_seconds=ref_s - overlap,
        precision=seconds_ratio(overlap, cut_s),
        recall=seconds_ratio(overlap, ref_s),
        no_ad_correct=cut_s == 0 and ref_s == 0,
    )


def aggregate_seconds(scores: list[SecondsScore]) -> dict:
    """Micro average: sum seconds across episodes, then take the ratios; undefined ratios stay None."""
    cut = sum(s.cut_seconds for s in scores)
    truth = sum(s.truth_seconds for s in scores)
    false_cut = sum(s.false_cut_seconds for s in scores)
    missed = sum(s.missed_seconds for s in scores)
    return {
        "episodes": len(scores),
        "duration": sum(s.duration for s in scores),
        "truth_seconds": truth,
        "cut_seconds": cut,
        "overlap_seconds": sum(s.overlap_seconds for s in scores),
        "false_cut_seconds": false_cut,
        "missed_seconds": missed,
        "precision": seconds_ratio(cut - false_cut, cut),
        "recall": seconds_ratio(truth - missed, truth),
        "no_ad_episodes_correct": sum(1 for s in scores if s.no_ad_correct),
    }
