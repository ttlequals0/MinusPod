"""Async fan-out runner: dispatches LLM calls and writes calls.jsonl."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from utils.time import utc_now_iso
from utils.prompt import scrub_description

from . import llm, parsing, pricing
from .config import BenchmarkConfig
from .corpus import Episode, load_episode, stamp_id_windows
from .metrics import compliance_score, refine_extraction_method, schema_audit
from .storage import (
    SCHEMA_VERSION,
    append_jsonl,
    append_response,
    hash_prompt,
    read_jsonl,
    safe_model_id,
    sanitize_error,
    scan_call_state,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkUnit:
    model_id: str
    provider_name: str
    episode_id: str
    trial: int
    window_index: int


@dataclass
class RunPaths:
    calls_jsonl: Path
    episode_results_jsonl: Path
    responses_dir: Path
    prompts_dir: Path

    @classmethod
    def for_root(cls, results_root: Path) -> "RunPaths":
        raw = results_root / "raw"
        return cls(
            calls_jsonl=raw / "calls.jsonl",
            episode_results_jsonl=raw / "episode_results.jsonl",
            responses_dir=raw / "responses",
            prompts_dir=raw / "prompts",
        )


@dataclass
class RunStats:
    total_units: int = 0
    skipped: int = 0
    completed: int = 0
    errored: int = 0


# Provider clients that talk to a chat model. Native System One providers take typed
# questions per transcript line and never see the JSON instructions.
_CHAT_CLIENTS = ("anthropic", "openai_compatible")


def uses_json_object_envelope(cfg: BenchmarkConfig, provider_name: str) -> bool:
    """Whether a provider's calls get production's json_object prompt shaping.

    Production sends chat models ``response_format: json_object`` and appends the list
    instruction to the window prompt, so a model returns ``{"ads": [...]}`` and not the
    single object json_object mode otherwise collapses the array into.
    """
    return (cfg.run.response_format == "json_object"
            and cfg.providers[provider_name].client in _CHAT_CLIENTS)


def effective_system_prompt(system_prompt: str, *, client: str | None, envelope: bool) -> str:
    """The system prompt as production's client for this provider sends it.

    The Anthropic client has no ``response_format``; it carries json_object mode as an
    ``<output_format>`` block on the system prompt. OpenAI-compatible endpoints get the
    format on the wire and the system prompt unchanged.
    """
    if envelope and client == "anthropic" and "<output_format>" not in system_prompt:
        return system_prompt + parsing.ANTHROPIC_JSON_FORMAT_INSTRUCTION
    return system_prompt


def build_work_list(
    cfg: BenchmarkConfig,
    episodes: list[Episode],
    *,
    completed: set[tuple[str, str, int, int, str]],
    prompt_hashes: dict[tuple[str, str, int, int], str],
    include_errored: bool = False,
    error_keys: set[tuple[str, str, int, int, str]] | None = None,
    include_truncated: bool = False,
    truncated_keys: set[tuple[str, str, int, int, str]] | None = None,
) -> tuple[list[WorkUnit], int]:
    """Return (units_to_run, count_skipped).

    A WorkUnit is included unless its (model, episode, trial, window_index, prompt_hash)
    is in ``completed``, except an errored record is rerun when ``include_errored`` and
    a truncated one when ``include_truncated``.
    """
    skipped = 0
    units: list[WorkUnit] = []
    for model in cfg.models:
        if model.deprecated:
            continue
        for ep in episodes:
            for trial in range(cfg.run.trials):
                for w in ep.windows:
                    ph = prompt_hashes.get((model.id, ep.ep_id, trial, w.index), "")
                    key = (model.id, ep.ep_id, trial, w.index, ph)
                    if key in completed:
                        if (include_errored and error_keys and key in error_keys) or (
                                include_truncated and truncated_keys and key in truncated_keys):
                            units.append(WorkUnit(model.id, model.provider, ep.ep_id, trial, w.index))
                        else:
                            skipped += 1
                            continue
                    else:
                        units.append(WorkUnit(model.id, model.provider, ep.ep_id, trial, w.index))
    return units, skipped


def _id_windows_for_episodes(episodes: list[Episode], addressing_mode: str) -> dict[str, list[list[dict]]]:
    """Per-episode sid-stamped segment lists, index-aligned with
    ``episode.windows``. Empty for 'timestamps' mode, which never touches sid."""
    if addressing_mode != "segment_ids":
        return {}
    return {ep.ep_id: stamp_id_windows(ep) for ep in episodes}


def precompute_prompt_hashes(
    cfg: BenchmarkConfig,
    episodes: list[Episode],
    *,
    system_prompt: str,
    addressing_mode: str = "timestamps",
) -> dict[tuple[str, str, int, int], str]:
    """User prompt is identical across (model, trial) but for the json_object envelope;
    cache once per (episode, window, envelope).

    The hash still varies per model (model id is hashed), so results expand to every
    (model, episode, trial, window_index) tuple for a flat lookup.
    """
    id_windows_by_ep = _id_windows_for_episodes(episodes, addressing_mode)
    active_models = [m for m in cfg.models if not m.deprecated]
    envelope_by_model = {m.id: uses_json_object_envelope(cfg, m.provider) for m in active_models}
    user_prompts: dict[tuple[str, int, bool], str] = {}
    for ep in episodes:
        id_windows = id_windows_by_ep.get(ep.ep_id)
        for w in ep.windows:
            id_segments = id_windows[w.index] if id_windows is not None else None
            for envelope in set(envelope_by_model.values()):
                user_prompts[(ep.ep_id, w.index, envelope)] = _build_user_prompt(
                    ep, w, total_windows=len(ep.windows),
                    addressing_mode=addressing_mode, id_segments=id_segments,
                    json_object_envelope=envelope,
                )
    windows = sorted({(ep_id, w_idx) for (ep_id, w_idx, _) in user_prompts})
    hash_by_model_window: dict[tuple[str, str, int], str] = {
        (model.id, ep_id, w_idx): hash_prompt(
            system_prompt=effective_system_prompt(
                system_prompt, client=cfg.providers[model.provider].client,
                envelope=envelope_by_model[model.id]),
            user_prompt=user_prompts[(ep_id, w_idx, envelope_by_model[model.id])],
            model=model.id,
            temperature=cfg.run.temperature,
        )
        for model in active_models
        for (ep_id, w_idx) in windows
    }
    return {
        (model_id, ep_id, trial, w_idx): h
        for (model_id, ep_id, w_idx), h in hash_by_model_window.items()
        for trial in range(cfg.run.trials)
    }


def reconstruct_user_prompt(record: dict, *, corpus_dir: Path) -> str:
    """Rebuild the exact user prompt for a calls.jsonl record from the corpus.

    Uses the record's ``addressing_mode`` (missing means 'timestamps') and
    ``json_object_envelope`` (missing means the call predates the list instruction).
    Deterministic while the episode's windows.json is unchanged; callers verify via
    prompt_hash.
    """
    episode = load_episode(corpus_dir / record["episode_id"])
    window_index = int(record["window_index"])
    if not 0 <= window_index < len(episode.windows):
        raise ValueError(
            f"window_index {window_index} out of range for {record['episode_id']} "
            f"({len(episode.windows)} windows); windows.json may have been regenerated"
        )
    window = episode.windows[window_index]
    addressing_mode = record.get("addressing_mode", "timestamps")
    id_segments = stamp_id_windows(episode)[window_index] if addressing_mode == "segment_ids" else None
    return _build_user_prompt(
        episode, window, total_windows=len(episode.windows),
        addressing_mode=addressing_mode, id_segments=id_segments,
        json_object_envelope=bool(record.get("json_object_envelope", False)),
    )


def _build_user_prompt(
    episode: Episode, window, *, total_windows: int,
    addressing_mode: str = "timestamps",
    id_segments: list[dict] | None = None,
    json_object_envelope: bool = False,
) -> str:
    description = scrub_description(episode.metadata.description, max_length=4000)
    description_section = f"\n\nEpisode description: {description}\n" if description else ""
    if addressing_mode == "segment_ids":
        transcript_lines = []
        # prefix each segment with its ID and display long gaps between segments
        min_gap_callout = 1.5
        gap_displayed = False
        prev_end = None
        for seg in id_segments or []:
            gap = max(0, seg['start'] - prev_end) if prev_end is not None else 0
            if gap >= min_gap_callout:
                transcript_lines.append(
                    f"[gap of {gap:.1f}s (no transcript, likely silence, jingle, or unintelligible speech)]"
                    if not gap_displayed
                    else f"[gap {gap:.1f}s]")
                gap_displayed = True
            transcript_lines.append(f"[{seg['sid']}] {seg['text']}")
            prev_end = seg['end']
    else:
        transcript_lines = window.transcript_lines
    prompt = parsing.format_window_prompt(
        podcast_name=episode.metadata.podcast_name,
        episode_title=episode.metadata.title,
        description_section=description_section,
        transcript_lines=transcript_lines,
        window_index=window.index,
        total_windows=total_windows,
        window_start=window.start,
        window_end=window.end,
        addressing_mode=addressing_mode,
    )
    # Appended last, as production's _call_llm_for_window does in json_object mode.
    if json_object_envelope:
        prompt += parsing.JSON_OBJECT_ADS_INSTRUCTION
    return prompt


async def run(
    cfg: BenchmarkConfig,
    episodes: list[Episode],
    *,
    paths: RunPaths,
    pricing_snapshot: pricing.PricingSnapshot,
    system_prompt: str,
    include_errored: bool = False,
    include_truncated: bool = False,
    addressing_mode: str = "timestamps",
) -> RunStats:
    prompt_hashes = precompute_prompt_hashes(
        cfg, episodes, system_prompt=system_prompt, addressing_mode=addressing_mode,
    )
    id_windows_by_ep = _id_windows_for_episodes(episodes, addressing_mode)

    completed, err_keys, trunc_keys = scan_call_state(paths.calls_jsonl)
    units, skipped = build_work_list(
        cfg, episodes,
        completed=completed,
        prompt_hashes=prompt_hashes,
        include_errored=include_errored,
        error_keys=err_keys if include_errored else None,
        include_truncated=include_truncated,
        truncated_keys=trunc_keys if include_truncated else None,
    )

    stats = RunStats(total_units=len(units) + skipped, skipped=skipped)

    if not units:
        return stats

    global_sema = asyncio.Semaphore(cfg.run.max_concurrent_calls)
    per_provider_sema = {name: asyncio.Semaphore(cfg.run.max_concurrent_per_provider) for name in cfg.providers}
    episodes_by_id = {ep.ep_id: ep for ep in episodes}

    async def execute(unit: WorkUnit) -> None:
        nonlocal stats
        provider_cfg = cfg.providers[unit.provider_name]
        episode = episodes_by_id[unit.episode_id]
        window = episode.windows[unit.window_index]
        id_windows = id_windows_by_ep.get(unit.episode_id)
        id_segments = id_windows[unit.window_index] if id_windows is not None else None
        envelope = uses_json_object_envelope(cfg, unit.provider_name)
        user_prompt = _build_user_prompt(
            episode, window, total_windows=len(episode.windows),
            addressing_mode=addressing_mode, id_segments=id_segments,
            json_object_envelope=envelope,
        )
        call_system_prompt = effective_system_prompt(
            system_prompt, client=provider_cfg.client, envelope=envelope)
        ph = prompt_hashes[(unit.model_id, unit.episode_id, unit.trial, unit.window_index)]

        async with global_sema, per_provider_sema[unit.provider_name]:
            call_id = _call_id(unit, ph)
            t0 = time.perf_counter()
            error_payload: dict | None = None
            response_text = ""
            input_tokens = output_tokens = 0
            json_format_used = "n/a"
            underlying_provider = unit.provider_name
            stop_reason: str | None = None
            native_accounting = None
            served_model = None
            cancelled = None
            parsed_ads: list[dict] = []
            extraction_method: str | None = None
            comp = 0.0
            in_cost = out_cost = total_cost = 0.0
            response_path: Path | None = None

            try:
                resp = await llm.call_with_retry(
                    provider=provider_cfg,
                    model_id=unit.model_id,
                    system_prompt=call_system_prompt,
                    user_prompt=user_prompt,
                    temperature=cfg.run.temperature,
                    max_tokens=cfg.run.max_tokens,
                    timeout=cfg.run.timeout_seconds,
                    response_format=cfg.run.response_format,
                    max_retries=cfg.run.max_retries,
                )
                response_text = resp.text
                input_tokens = resp.input_tokens
                output_tokens = resp.output_tokens
                json_format_used = resp.json_format_used
                underlying_provider = resp.underlying_provider
                stop_reason = resp.stop_reason
                native_accounting = resp.native_accounting
                served_model = resp.served_model
            except asyncio.CancelledError as e:
                cancelled = e
                error_payload = sanitize_error(e)
                native_accounting = getattr(e, 'native_accounting', None)
            except Exception as e:
                error_payload = sanitize_error(e)
                native_accounting = getattr(e, 'native_accounting', None)
            if native_accounting is not None:
                input_tokens = native_accounting['input_tokens']
                output_tokens = native_accounting['output_tokens']

            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            id_contract_miss = False
            try:
                if addressing_mode == "segment_ids":
                    parsed_ads, extraction_method, id_contract_miss = _parse_id_response(response_text, id_segments)
                else:
                    parsed_ads, extraction_method = _parse_response(response_text)
                extraction_method = refine_extraction_method(extraction_method, response_text)
                comp = compliance_score(extraction_method, envelope_requested=envelope)
                cost_lookup = pricing_snapshot.lookup(unit.model_id)
                if cost_lookup is not None and native_accounting is None:
                    in_cost, out_cost, total_cost = pricing.cost_usd(
                        cost_lookup, input_tokens=input_tokens, output_tokens=output_tokens
                    )
                response_path = append_response(paths.responses_dir, unit.model_id, call_id, response_text)
            except Exception as post_e:
                if error_payload is None:
                    error_payload = sanitize_error(post_e)
                else:
                    logger.exception("post-LLM error after LLM also errored: %s", post_e)
            violations = schema_audit(parsed_ads)

            record = {
                "schema_version": SCHEMA_VERSION,
                "call_id": call_id,
                "timestamp": utc_now_iso(),
                "model": unit.model_id,
                "provider_config": unit.provider_name,
                "underlying_provider": underlying_provider,
                "served_model": served_model,
                "episode_id": unit.episode_id,
                "trial": unit.trial,
                "window_index": unit.window_index,
                "temperature": cfg.run.temperature,
                "max_tokens": cfg.run.max_tokens,
                "addressing_mode": addressing_mode,
                "json_object_envelope": envelope,
                "prompt_hash": ph,
                "response_time_ms": elapsed_ms,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "input_cost_usd_at_runtime": round(in_cost, 6),
                "output_cost_usd_at_runtime": round(out_cost, 6),
                "total_cost_usd_at_runtime": round(total_cost, 6),
                "pricing_snapshot_id_at_runtime": pricing_snapshot.captured_at,
                "json_format_used": json_format_used,
                "stop_reason": stop_reason,
                # Provider-normalized truncation flag. The Anthropic SDK uses
                # 'max_tokens'; OpenAI-compatible SDKs use 'length'. A True
                # here means the model ran out of budget mid-response.
                "truncated": stop_reason in ("length", "max_tokens"),
                # Cheap "verbose model" signal: output exceeded the legacy 1024-token
                # reviewer cap (chatty models like phi-4 or some Gemini variants), even
                # when not truncated.
                "over_1024_tokens": (output_tokens or 0) > 1024,
                "response_path": str(response_path.relative_to(paths.calls_jsonl.parent)) if response_path else None,
                "extraction_method": extraction_method,
                "compliance_score": comp,
                "id_contract_miss": id_contract_miss,
                "parsed_ads": parsed_ads,
                "schema_violations": asdict(violations),
                "windows_stale": False,
                "error": error_payload,
            }
            if native_accounting is not None:
                record['native_accounting'] = native_accounting
                record['known_total_cost_usd_at_runtime'] = native_accounting['known_cost_usd']
                record['total_cost_usd_at_runtime'] = (
                    native_accounting['known_cost_usd']
                    if native_accounting['unknown_cost_request_count'] == 0 else None)
                record['input_cost_usd_at_runtime'] = (
                    native_accounting['known_cost_usd']
                    if native_accounting['cost_source'] == 'estimated' else None)
                record['output_cost_usd_at_runtime'] = (
                    0 if native_accounting['cost_source'] == 'estimated' else None)
            try:
                append_jsonl(paths.calls_jsonl, record)
            except Exception as write_e:
                logger.exception("failed to append calls.jsonl record %s: %s", call_id, write_e)
                return

            if cancelled is not None:
                raise cancelled
            if error_payload:
                stats.errored += 1
            else:
                stats.completed += 1

    await asyncio.gather(*(execute(u) for u in units), return_exceptions=False)

    derive_episode_results(cfg, episodes, paths=paths)
    return stats


def derive_episode_results(cfg: BenchmarkConfig, episodes: list[Episode], *, paths: RunPaths) -> None:
    """Recompute episode_results.jsonl from calls.jsonl. Idempotent."""
    if paths.episode_results_jsonl.exists():
        paths.episode_results_jsonl.unlink()

    by_trial: dict[tuple[str, str, int], list[dict]] = {}
    for rec in read_jsonl(paths.calls_jsonl):
        if rec.get("error"):
            continue
        key = (rec["model"], rec["episode_id"], rec["trial"])
        by_trial.setdefault(key, []).append(rec)

    episodes_by_id = {ep.ep_id: ep for ep in episodes}
    for (model, episode_id, trial), records in by_trial.items():
        episode = episodes_by_id.get(episode_id)
        if episode is None:
            continue
        if len(records) < len(episode.windows):
            continue
        records.sort(key=lambda r: r["window_index"])
        all_ads: list[dict] = []
        window_ids: list[int] = []
        for r in records:
            for ad in r.get("parsed_ads") or []:
                all_ads.append(ad)
                window_ids.append(r["window_index"])
        deduped = parsing.deduplicate_window_ads(all_ads, window_ids=window_ids)
        append_jsonl(paths.episode_results_jsonl, {
            "schema_version": SCHEMA_VERSION,
            "model": model,
            "episode_id": episode_id,
            "trial": trial,
            "window_count": len(records),
            "merged_ads": deduped,
            "total_input_tokens": sum(r.get("input_tokens", 0) for r in records),
            "total_output_tokens": sum(r.get("output_tokens", 0) for r in records),
            "total_response_time_ms": sum(r.get("response_time_ms", 0) for r in records),
        })


def _parse_response(text: str) -> tuple[list[dict], str | None]:
    if not text:
        return [], None
    _, method = parsing.extract_json_ads_array(text)
    parsed = parsing.parse_ads_from_response(text) or []
    return list(parsed), method


def _parse_id_response(text: str, id_segments: list[dict] | None) -> tuple[list[dict], str | None, bool]:
    """ID-addressing mode response parse.

    Returns (ads_in_seconds, extraction_method, id_contract_miss).
    ``id_contract_miss`` is True when the model ignored the id contract and the
    harness fell back to timestamp parsing (approximate boundaries; counted per model).

    Does not call ``extract_json_ads_array``: ``parse_id_ads_from_response`` already
    extracts the JSON. Success reports the fixed 'segment_id_direct' method (see
    metrics.EXACT_METHOD_SCORES); the fallback delegates to ``_parse_response``, so it
    reports the same extraction_method and compliance score a timestamps-mode call
    would for that text.
    """

    if not text:
        return [], None, False
    ads, used_ids = parsing.parse_id_ads_from_response(text)
    if used_ids:
        resolved = parsing.resolve_segment_id_ads(ads, id_segments or [])
        return resolved, "segment_id_direct", False
    parsed, method = _parse_response(text)
    return parsed, method, True


def _call_id(unit: WorkUnit, prompt_hash: str) -> str:
    safe_model = safe_model_id(unit.model_id)
    short_hash = prompt_hash.split(":", 1)[-1][:12]
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{safe_model}_{unit.episode_id}_t{unit.trial}_w{unit.window_index}_{short_hash}_{ts}"
