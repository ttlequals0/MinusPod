"""End-to-end scoring of a live instance's final cuts against corpus truth, in seconds."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

from .capture import CaptureError, fetch_episode_and_segments, get_json
from .corpus import hash_segments, list_episodes, load_metadata
from .metrics import Span, SecondsScore, aggregate_seconds, score_seconds, span_seconds, union_spans
from .truth_parser import TruthParseError, parse as parse_truth, validate_logical


@dataclass
class EpisodeRow:
    ep_id: str
    score: SecondsScore
    pending_review_seconds: float


def _spans(markers: list[dict]) -> list[Span]:
    return [(float(m["start"]), float(m["end"])) for m in markers]


def cut_markers(episode_data: dict) -> list[dict]:
    """adMarkers is the server's accepted-and-cut bucket; an explicit was_cut false is still excluded."""
    return [m for m in episode_data.get("adMarkers") or [] if m.get("was_cut", True)]


class NotCompleted(CaptureError):
    pass


def _require_completed(episode_data: dict) -> None:
    if episode_data.get("status") != "completed":
        raise NotCompleted(f"episode status is {episode_data.get('status')!r}, not completed")


def score_episode(
    client: httpx.Client,
    base_url: str,
    ep_dir: Path,
) -> EpisodeRow | str:
    """Return the scored row, or a skip reason string."""
    meta = load_metadata(ep_dir / "metadata.toml")
    try:
        truth = parse_truth(ep_dir / "truth.txt")
        validate_logical(truth, episode_duration=meta.duration)
    except (TruthParseError, OSError) as e:
        return f"truth unreadable: {e}"

    root = f"{base_url.rstrip('/')}/api/v1/feeds/{meta.podcast_slug}/episodes/{meta.episode_id}"
    try:
        episode_data, segments_data = fetch_episode_and_segments(client, root, _require_completed)
    except NotCompleted as e:
        return str(e)
    except CaptureError as e:
        return f"unavailable on instance: {e}"

    segments = segments_data.get("segments")
    if not segments:
        return "instance has no original segments"
    if hash_segments(segments) != meta.segments_hash:
        return "audio differs from the labelled audio (segments hash mismatch)"

    score = score_seconds(
        _spans(cut_markers(episode_data)),
        [(a.start, a.end) for a in truth.ads],
        meta.duration,
    )
    pending = span_seconds(union_spans(_spans(episode_data.get("pendingReviewMarkers") or []), hi=meta.duration))
    return EpisodeRow(ep_id=ep_dir.name, score=score, pending_review_seconds=pending)


def instance_version(client: httpx.Client, base_url: str) -> str:
    try:
        return str(get_json(client, f"{base_url.rstrip('/')}/api/v1/health").get("version") or "unknown")
    except (CaptureError, httpx.HTTPError, ValueError):
        return "unknown"


def run_e2e(
    client: httpx.Client,
    base_url: str,
    corpus_dir: Path,
    *,
    only: list[str] | None = None,
) -> dict:
    rows: list[EpisodeRow] = []
    skipped: list[dict] = []
    for ep_id in list_episodes(corpus_dir):
        if only and ep_id not in only:
            continue
        result = score_episode(client, base_url, corpus_dir / ep_id)
        if isinstance(result, str):
            skipped.append({"ep_id": ep_id, "reason": result})
        else:
            rows.append(result)
    return {
        "app_version": instance_version(client, base_url),
        "scored": len(rows),
        "skipped": skipped,
        "episodes": [
            {"ep_id": r.ep_id, **asdict(r.score), "pending_review_seconds": r.pending_review_seconds}
            for r in rows
        ],
        "totals": {
            **aggregate_seconds([r.score for r in rows]),
            "pending_review_seconds": sum(r.pending_review_seconds for r in rows),
        },
    }


def _fmt_ratio(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.3f}"


def format_report(result: dict) -> str:
    t = result["totals"]
    lines = [
        f"app version: {result['app_version']}",
        f"episodes scored: {result['scored']}, skipped: {len(result['skipped'])}",
        "",
        "| episode | duration s | truth s | cut s | overlap s | false-cut s | missed s | pending-review s | precision | recall |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    def row(name: str, d: dict) -> str:
        return (
            f"| {name} | {d['duration']:.1f} | {d['truth_seconds']:.1f} | {d['cut_seconds']:.1f} | "
            f"{d['overlap_seconds']:.1f} | {d['false_cut_seconds']:.1f} | {d['missed_seconds']:.1f} | "
            f"{d['pending_review_seconds']:.1f} | {_fmt_ratio(d['precision'])} | {_fmt_ratio(d['recall'])} |"
        )

    lines += [row(e["ep_id"], e) for e in result["episodes"]]
    lines.append(row("TOTAL (micro)", t))
    if result["skipped"]:
        lines += ["", "skipped:"]
        lines += [f"- {s['ep_id']}: {s['reason']}" for s in result["skipped"]]
    return "\n".join(lines)
