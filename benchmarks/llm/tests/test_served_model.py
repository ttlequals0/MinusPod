"""Call records carry the model that actually served the response."""
from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from types import SimpleNamespace

import openai
import pytest

from benchmark import llm, report, runner
from benchmark.config import ModelConfig, ProviderConfig
from benchmark.pricing import ModelPrice, PricingSnapshot
from benchmark.report.aggregate import _aggregate
from benchmark.storage import append_jsonl, read_jsonl

from .test_report import CALL_RECORD_TEMPLATE


def _fake_openai(monkeypatch, body_model):
    msg = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="[]"), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        model=body_model,
    )

    class _Client:
        def __init__(self, **_):
            async def create(**_kw):
                return msg
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    monkeypatch.setattr(openai, "AsyncOpenAI", _Client)
    monkeypatch.setattr(llm, "secret", lambda _name: "k")


def _call_openai():
    provider = ProviderConfig(name="openrouter", client="openai_compatible",
                              api_key_env="K", base_url="http://x")
    return asyncio.run(llm._call_openai_compatible(
        provider=provider, model_id="openrouter/free", system_prompt="S", user_prompt="U",
        temperature=0.0, max_tokens=10, timeout=5, response_format="json_object"))


def test_openai_response_model_becomes_served_model(monkeypatch):
    _fake_openai(monkeypatch, "vendor/some-free-model")
    assert _call_openai().served_model == "vendor/some-free-model"


def test_missing_model_gives_none(monkeypatch):
    _fake_openai(monkeypatch, None)
    assert _call_openai().served_model is None


def test_runner_record_contains_served_model(tmp_path, minimal_cfg, make_episode, pricing_snapshot, monkeypatch):
    async def fake_call(**_kw):
        return llm.LLMResponse(text="[]", input_tokens=1, output_tokens=1,
                               json_format_used="native", underlying_provider="p",
                               served_model="vendor/a")

    monkeypatch.setattr(runner.llm, "call_with_retry", fake_call)
    paths = runner.RunPaths.for_root(tmp_path)
    asyncio.run(runner.run(minimal_cfg, [make_episode(n_windows=1)], paths=paths,
                           pricing_snapshot=pricing_snapshot, system_prompt="S"))
    records = list(read_jsonl(paths.calls_jsonl))
    assert records and all(r["served_model"] == "vendor/a" for r in records)


def _render(tmp_path, cfg, make_episode, pricing_snapshot, rows):
    tmp_path.mkdir(exist_ok=True)
    calls = tmp_path / "calls.jsonl"
    for i, (model, served) in enumerate(rows):
        rec = {**CALL_RECORD_TEMPLATE, "call_id": f"c{i}", "trial": i, "model": model,
               "parsed_ads": [{"start_time": 0.0, "end_time": 30.0}]}
        if served is not None:
            rec["served_model"] = served
        append_jsonl(calls, rec)
    out = tmp_path / "report.md"
    report.render(cfg=cfg, episodes=[make_episode(n_windows=1)], calls_path=calls,
                  pricing_snapshot=pricing_snapshot, output_path=out, assets_dir=tmp_path / "assets")
    return out.read_text()


def _section(text, heading):
    """Body of one section, up to the next heading."""
    level = "#" * (len(heading) - len(heading.lstrip("#")))
    return re.split(rf"\n#{{1,{len(level)}}} ", text.split(heading, 1)[1], maxsplit=1)[0]


@pytest.fixture
def router_cfg(minimal_cfg):
    models = [*minimal_cfg.models, ModelConfig(id="rtr", provider="openrouter", router=True)]
    return replace(minimal_cfg, models=models)


ROWS = [("m1", "a/x"), ("rtr", "a/x"), ("rtr", "a/x"), ("rtr", "b/y")]


def test_router_marked_in_every_table(tmp_path, router_cfg, make_episode, pricing_snapshot):
    pricing_snapshot.entries.append(ModelPrice("rtr", "rtr", 3.0, 15.0))
    pricing_snapshot._index["rtr"] = pricing_snapshot.entries[-1]
    text = _render(tmp_path, router_cfg, make_episode, pricing_snapshot, ROWS)
    for heading in ("## TL;DR", "## Precision, recall, and FP/FN breakdown", "## Cost breakdown", "## Quick Comparison"):
        body = _section(text, heading)
        assert "`rtr (router)`" in body, heading
        assert "`rtr`" not in body, heading
        assert "`m1`" in body and "`m1 (router)`" not in body, heading
    routed = _section(text, "### Routed Models")
    assert "- `rtr (router)`: `a/x`: 2, `b/y`: 1" in routed
    assert text.index("### Parser stress test") < text.index("### Routed Models")


def test_free_variant_row_in_free_tier_and_accuracy(tmp_path, minimal_cfg, make_episode, pricing_snapshot):
    cfg = replace(minimal_cfg, models=[*minimal_cfg.models,
                                       ModelConfig(id="fv", provider="openrouter", free_variant=True)])
    pricing_snapshot.entries.append(ModelPrice("fv", "fv", 3.0, 15.0))
    pricing_snapshot._index["fv"] = pricing_snapshot.entries[-1]
    text = _render(tmp_path, cfg, make_episode, pricing_snapshot, [("m1", None), ("fv", "a/x")])
    free = _section(text, "### Best Free-Tier (F0.5)")
    assert "`fv (free variant available)`" in free
    assert "Rows marked (free variant available) were measured on the paid route;" in free
    assert "`fv (free variant available)`" in _section(text, "### Best Accuracy (F0.5 @ IoU >= 0.5)")
    value = _section(text, "### Best Value (F0.5 per dollar)")
    assert "`fv (free variant available)`" in value
    assert "rows with a free variant are also listed under Best Free-Tier below" in value
    assert "### Routed Models" not in text


def test_unflagged_model_with_varying_served_model_not_marked(tmp_path, minimal_cfg, make_episode, pricing_snapshot):
    text = _render(tmp_path, minimal_cfg, make_episode, pricing_snapshot,
                   [("m1", "a/x"), ("m1", "a/x"), ("m1", "b/y")])
    assert "Routed Models" not in text
    assert "(router)" not in text


def test_no_router_rows_no_section(tmp_path, minimal_cfg, make_episode, pricing_snapshot):
    text = _render(tmp_path, minimal_cfg, make_episode, pricing_snapshot, [("m1", None), ("m1", None)])
    assert "Routed Models" not in text
    assert "(router)" not in text


def test_router_without_served_model_has_no_bullet(tmp_path, router_cfg, make_episode, pricing_snapshot):
    text = _render(tmp_path, router_cfg, make_episode, pricing_snapshot, [("m1", None), ("rtr", None)])
    routed = _section(text, "### Routed Models")
    assert "- `rtr (router)`:" not in routed


def test_router_without_calls_has_no_section(tmp_path, router_cfg, make_episode, pricing_snapshot):
    text = _render(tmp_path, router_cfg, make_episode, pricing_snapshot, [("m1", None)])
    assert "Routed Models" not in text


def test_free_variant_is_priced_at_zero_even_with_paid_twin():
    snap = PricingSnapshot(captured_at="t", entries=[
        ModelPrice("nemotron35lightning", "nvidia/nemotron-3.5-lightning", 1.0, 2.0)])
    free = snap.lookup("nvidia/nemotron-3.5-lightning:free")
    assert (free.input_cost_per_mtok, free.output_cost_per_mtok) == (0.0, 0.0)
    assert snap.lookup("nvidia/nemotron-3.5-lightning").input_cost_per_mtok == 1.0
    assert snap.lookup("openrouter/free") is None


def test_report_renders_when_a_call_has_no_runtime_cost(tmp_path, minimal_cfg, make_episode, pricing_snapshot):
    calls = tmp_path / "calls.jsonl"
    append_jsonl(calls, {**CALL_RECORD_TEMPLATE, "call_id": "c0", "total_cost_usd_at_runtime": None})
    out = tmp_path / "report.md"
    report.render(cfg=minimal_cfg, episodes=[make_episode(n_windows=1)], calls_path=calls,
                  pricing_snapshot=pricing_snapshot, output_path=out, assets_dir=tmp_path / "assets")
    assert out.read_text()


def _decision_cfg(minimal_cfg, client="typesafe"):
    providers = {**minimal_cfg.providers, "dec": ProviderConfig(name="dec", client=client, api_key_env="K", base_url="http://x")}
    models = [*minimal_cfg.models, ModelConfig(id="dm", provider="dec")]
    return replace(minimal_cfg, providers=providers, models=models)


@pytest.mark.parametrize("client", ["typesafe", "systemone_compatible"])
def test_decision_row_marked_and_compliance_not_applicable(tmp_path, minimal_cfg, make_episode, pricing_snapshot, monkeypatch, client):
    monkeypatch.setitem(CALL_RECORD_TEMPLATE, "compliance_score", 0.85)
    for mid in ("dm", "m1"):
        pricing_snapshot.entries.append(ModelPrice(mid, mid, 3.0, 15.0))
        pricing_snapshot._index[mid] = pricing_snapshot.entries[-1]
    text = _render(tmp_path, _decision_cfg(minimal_cfg, client), make_episode, pricing_snapshot,
                   [("m1", None), ("dm", None)])
    acc = _section(text, "### Best Accuracy (F0.5 @ IoU >= 0.5)")
    dec_row = next(l for l in acc.splitlines() if "`dm (decision)`" in l)
    chat_row = next(l for l in acc.splitlines() if "`m1`" in l)
    assert "| n/a |" in dec_row and "0.85" not in dec_row and "brittle JSON" not in dec_row
    assert "| 0.85 |" in chat_row and "(!) brittle JSON" in chat_row
    assert "Rows marked (decision) are decision models: they answer yes or no per transcript line and return no JSON, so JSON compliance does not apply to them." in text
    assert "report_assets/compliance.svg" in text

    only = _render(tmp_path / "only", _decision_cfg(minimal_cfg, client), make_episode, pricing_snapshot, [("dm", None)])
    assert "report_assets/compliance.svg" not in only and "report_assets/parser_stress.svg" not in only
    assert "every model in this roster is a decision model" in only


def test_cost_per_episode_is_a_mean_over_episodes(tmp_path, minimal_cfg, make_episode, pricing_snapshot):
    calls = tmp_path / "calls.jsonl"
    for i, ep in enumerate(("ep-001", "ep-002", "ep-003")):
        append_jsonl(calls, {**CALL_RECORD_TEMPLATE, "call_id": f"c{i}", "episode_id": ep,
                             "input_tokens": 1_000_000, "output_tokens": 0})
    by_model, _ = _aggregate(list(read_jsonl(calls)), [make_episode(ep, n_windows=1) for ep in ("ep-001", "ep-002", "ep-003")],
                             pricing_snapshot=pricing_snapshot)
    assert by_model["m1"].total_episode_cost == pytest.approx(3.0)
    assert by_model["m1"].corpus_pass_cost == pytest.approx(9.0)
