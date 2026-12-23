"""Truncation, fenced JSON and broken JSON are three different caveats."""
from __future__ import annotations

from benchmark import report
from benchmark.metrics import FENCED_METHOD, refine_extraction_method
from benchmark.report.aggregate import ModelStats, relabel_fenced
from benchmark.report.sections import _compliance_cell, _reliability_flags, _render_deprecated
from benchmark.storage import append_jsonl, append_response

CALL_RECORD_TEMPLATE = {
    "schema_version": 1, "provider_config": "openrouter", "underlying_provider": "OpenRouter",
    "episode_id": "ep-001", "window_index": 0, "temperature": 0.0, "prompt_hash": "sha256:abc",
    "response_time_ms": 1500, "input_tokens": 1000, "output_tokens": 100,
    "total_cost_usd_at_runtime": 0.005, "json_format_used": "native",
    "schema_violations": {"missing_required": 0, "wrong_type": 0, "extra_keys": 0,
                          "out_of_range": 0, "extra_key_names": []},
    "windows_stale": False, "error": None,
}

FENCED_OBJECT = '```json\n{"ads": [{"start": 1.0, "end": 40.0}]}\n```'


def test_whole_response_fenced_json_is_a_fence():
    assert refine_extraction_method("regex_json_array", FENCED_OBJECT) == FENCED_METHOD
    assert refine_extraction_method("regex_json_array", '```\n{"ads": []}\n```\n') == FENCED_METHOD
    assert refine_extraction_method("regex_json_array", '  ```json\n[]\n```  ') == FENCED_METHOD


def test_json_dug_out_of_prose_stays_a_regex_rescue():
    prose = 'Here are the ads:\n```json\n{"ads": []}\n```'
    assert refine_extraction_method("regex_json_array", prose) == "regex_json_array"
    trailing = '```json\n{"ads": []}\n```\nLet me know if you need more.'
    assert refine_extraction_method("regex_json_array", trailing) == "regex_json_array"
    broken = '```json\n{"ads": [}\n```'
    assert refine_extraction_method("regex_json_array", broken) == "regex_json_array"


def test_other_methods_and_missing_bodies_pass_through():
    assert refine_extraction_method("json_object_ads_key", FENCED_OBJECT) == "json_object_ads_key"
    assert refine_extraction_method(None, FENCED_OBJECT) is None
    assert refine_extraction_method("regex_json_array", None) == "regex_json_array"
    assert refine_extraction_method("regex_json_array", "") == "regex_json_array"


def test_relabel_fenced_rescored_from_stored_bodies(tmp_path):
    responses = tmp_path / "responses"
    append_response(responses, "m1", "c-fenced", FENCED_OBJECT)
    append_response(responses, "m1", "c-prose", 'Sure! [{"start": 1, "end": 2}] hope that helps')
    calls = [
        {"model": "m1", "call_id": "c-fenced", "extraction_method": "regex_json_array",
         "compliance_score": 0.4},
        {"model": "m1", "call_id": "c-prose", "extraction_method": "regex_json_array",
         "compliance_score": 0.4},
        {"model": "m1", "call_id": "c-clean", "extraction_method": "json_object_ads_key",
         "compliance_score": 1.0},
        {"model": "m2", "call_id": "c-noshard", "extraction_method": "regex_json_array",
         "compliance_score": 0.4},
    ]
    out = relabel_fenced(calls, responses)
    assert [(r["extraction_method"], r["compliance_score"]) for r in out] == [
        (FENCED_METHOD, 0.6), ("regex_json_array", 0.4),
        ("json_object_ads_key", 1.0), ("regex_json_array", 0.4),
    ]
    # The input rows are not mutated, and no directory means no change.
    assert calls[0]["extraction_method"] == "regex_json_array"
    assert relabel_fenced(calls, None) is calls


def _stats(**kwargs) -> ModelStats:
    base = dict(model="m", call_count=100, json_compliance_mean=1.0)
    return ModelStats(**{**base, **kwargs})


def test_truncated_flag_carries_the_share_and_has_a_floor():
    assert _reliability_flags(_stats(truncated_count=32)) == "(!) truncated 32%"
    assert _reliability_flags(_stats(truncated_count=5)) == "(!) truncated 5%"
    assert _reliability_flags(_stats(truncated_count=4)) == ""


def test_fence_only_shortfall_is_not_called_brittle():
    fenced = _stats(json_compliance_mean=0.6, json_compliance_unfenced_mean=1.0, fenced_count=100)
    assert _reliability_flags(fenced) == "(!) fenced JSON"
    # Fences plus other damage is brittle.
    mixed = _stats(json_compliance_mean=0.6, json_compliance_unfenced_mean=0.7, fenced_count=40)
    assert _reliability_flags(mixed) == "(!) brittle JSON"
    assert _reliability_flags(_stats(json_compliance_mean=0.6)) == "(!) brittle JSON"


def test_decision_models_get_neither_flag():
    s = _stats(decision=True, truncated_count=50, json_compliance_mean=0.0)
    assert _reliability_flags(s) == ""


def test_report_scores_compliance_on_finished_responses(
        tmp_path, minimal_cfg, make_episode, pricing_snapshot):
    """A model that runs out of tokens is flagged truncated, not brittle."""
    ep = make_episode(n_windows=1)
    calls = tmp_path / "calls.jsonl"
    responses = tmp_path / "responses"
    for trial in range(4):
        cut_off = trial < 2
        append_jsonl(calls, {
            **CALL_RECORD_TEMPLATE, "call_id": f"t{trial}", "model": "thinker", "trial": trial,
            "parsed_ads": [], "truncated": cut_off,
            "extraction_method": None if cut_off else "json_object_ads_key",
            "compliance_score": 0.0 if cut_off else 1.0,
        })
        append_jsonl(calls, {
            **CALL_RECORD_TEMPLATE, "call_id": f"f{trial}", "model": "fencer", "trial": trial,
            "parsed_ads": [], "truncated": False, "json_object_envelope": True,
            "extraction_method": "regex_json_array", "compliance_score": 0.4,
        })
        append_response(responses, "fencer", f"f{trial}", FENCED_OBJECT)
    out = tmp_path / "report.md"
    report.render(
        cfg=minimal_cfg, episodes=[ep], calls_path=calls, pricing_snapshot=pricing_snapshot,
        output_path=out, assets_dir=tmp_path / "assets", responses_dir=responses,
    )
    lines = out.read_text().splitlines()
    thinker = next(line for line in lines if line.startswith("| ") and "`thinker`" in line)
    fencer = next(line for line in lines if line.startswith("| ") and "`fencer`" in line)
    assert "(!) truncated 50%" in thinker and "brittle JSON" not in thinker
    assert "| 1.00 |" in thinker
    assert "(!) fenced JSON" in fencer and "brittle JSON" not in fencer
    assert "| 0.60 |" in fencer


def test_raised_cap_flag_follows_the_truncated_flag():
    s = _stats(truncated_count=10, raised_cap_count=32, max_cap_seen=16384)
    assert _reliability_flags(s) == "(!) truncated 10% (!) max_tokens 16384 on 32% of calls"
    assert _reliability_flags(_stats(raised_cap_count=1, max_cap_seen=8192)) == "(!) max_tokens 8192 on 1% of calls"
    assert _reliability_flags(_stats(raised_cap_count=0)) == ""
    assert _reliability_flags(_stats(decision=True, raised_cap_count=5, max_cap_seen=8192)) == ""


def test_all_truncated_model_shows_na_and_only_the_truncated_flag():
    s = _stats(truncated_count=100, json_compliance_mean=None)
    assert _compliance_cell(s) == "n/a"
    assert _reliability_flags(s) == "(!) truncated 100%"


def _render(tmp_path, cfg, ep, pricing_snapshot, rows):
    calls = tmp_path / "calls.jsonl"
    for r in rows:
        append_jsonl(calls, {**CALL_RECORD_TEMPLATE, "parsed_ads": [], **r})
    out = tmp_path / "report.md"
    report.render(
        cfg=cfg, episodes=[ep], calls_path=calls, pricing_snapshot=pricing_snapshot,
        output_path=out, assets_dir=tmp_path / "assets",
    )
    return out.read_text().splitlines()


def _row(lines, model):
    return next(line for line in lines if line.startswith("| ") and f"`{model}`" in line)


def test_report_all_truncated_model_and_cap_flag(tmp_path, minimal_cfg, make_episode, pricing_snapshot):
    ep = make_episode(n_windows=1)
    rows = []
    for trial in range(4):
        rows.append({"call_id": f"a{trial}", "model": "cutoff", "trial": trial, "truncated": True,
                     "extraction_method": None, "compliance_score": 0.0})
        rows.append({"call_id": f"b{trial}", "model": "raised", "trial": trial, "truncated": False,
                     "extraction_method": "json_object_ads_key", "compliance_score": 1.0,
                     **({"max_tokens": 16384} if trial < 2 else {})})
        rows.append({"call_id": f"c{trial}", "model": "plain", "trial": trial, "truncated": False,
                     "extraction_method": "json_object_ads_key", "compliance_score": 1.0})
    lines = _render(tmp_path, minimal_cfg, ep, pricing_snapshot, rows)
    cutoff, raised, plain = (_row(lines, m) for m in ("cutoff", "raised", "plain"))
    assert "(!) truncated 100%" in cutoff and "brittle JSON" not in cutoff and "| n/a |" in cutoff
    assert "(!) max_tokens 16384 on 50% of calls" in raised
    assert "max_tokens" not in plain


def test_rerun_row_replaces_the_truncated_row_in_the_report(tmp_path, minimal_cfg, make_episode, pricing_snapshot):
    ep = make_episode(n_windows=1)
    rows = [{"call_id": f"t{t}", "model": "thinker", "trial": t, "truncated": True,
             "extraction_method": None, "compliance_score": 0.0} for t in range(4)]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    before = _row(_render(tmp_path / "a", minimal_cfg, ep, pricing_snapshot, rows), "thinker")
    assert "(!) truncated 100%" in before
    rerun = [{"call_id": f"r{t}", "model": "thinker", "trial": t, "truncated": t == 3, "max_tokens": 16384,
              "extraction_method": None if t == 3 else "json_object_ads_key",
              "compliance_score": 0.0 if t == 3 else 1.0} for t in range(4)]
    after = _row(_render(tmp_path / "b", minimal_cfg, ep, pricing_snapshot, rows + rerun), "thinker")
    assert "(!) truncated 25%" in after
    assert "(!) max_tokens 16384 on 100% of calls" in after


def test_deprecated_line_carries_the_truncated_flag():
    out = _render_deprecated({"m": _stats(model="m", call_count=100, truncated_count=68)})
    assert "(!) truncated 68%" in out
