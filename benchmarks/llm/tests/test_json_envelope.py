"""The benchmark shapes json_object calls the way production does."""
from __future__ import annotations

import asyncio
import dataclasses

from ad_detector.prompts import json_object_list_instruction

from benchmark import parsing, runner
from benchmark.config import ModelConfig, ProviderConfig
from benchmark.corpus import load_episode
from benchmark.metrics import compliance_score
from benchmark.storage import hash_prompt, read_jsonl


def _with_providers(cfg):
    providers = dict(cfg.providers)
    providers["anthropic_direct"] = ProviderConfig(
        name="anthropic_direct", client="anthropic", api_key_env="A", base_url=None)
    providers["typesafe"] = ProviderConfig(
        name="typesafe", client="typesafe", api_key_env="T", base_url=None)
    models = [
        ModelConfig(id="m1", provider="openrouter"),
        ModelConfig(id="claude-x", provider="anthropic_direct"),
        ModelConfig(id="jev-latest", provider="typesafe"),
    ]
    return dataclasses.replace(cfg, providers=providers, models=models)


def test_instruction_is_productions():
    assert parsing.JSON_OBJECT_ADS_INSTRUCTION == json_object_list_instruction("ads")


def test_envelope_applies_to_chat_clients_only(minimal_cfg):
    cfg = _with_providers(minimal_cfg)
    assert runner.uses_json_object_envelope(cfg, "openrouter")
    assert runner.uses_json_object_envelope(cfg, "anthropic_direct")
    assert not runner.uses_json_object_envelope(cfg, "typesafe")


def test_envelope_off_when_response_format_is_not_json_object(minimal_cfg):
    cfg = dataclasses.replace(
        minimal_cfg, run=dataclasses.replace(minimal_cfg.run, response_format="none"))
    assert not runner.uses_json_object_envelope(cfg, "openrouter")


def test_user_prompt_ends_with_instruction_only_when_requested(make_episode):
    ep = make_episode(n_windows=1)
    plain = runner._build_user_prompt(ep, ep.windows[0], total_windows=1)
    shaped = runner._build_user_prompt(
        ep, ep.windows[0], total_windows=1, json_object_envelope=True)
    assert parsing.JSON_OBJECT_ADS_INSTRUCTION not in plain
    assert shaped == plain + parsing.JSON_OBJECT_ADS_INSTRUCTION


def test_anthropic_system_prompt_gets_output_format_block_once():
    shaped = runner.effective_system_prompt("S", client="anthropic", envelope=True)
    assert shaped == "S" + parsing.ANTHROPIC_JSON_FORMAT_INSTRUCTION
    assert runner.effective_system_prompt(shaped, client="anthropic", envelope=True) == shaped
    assert runner.effective_system_prompt("S", client="anthropic", envelope=False) == "S"
    assert runner.effective_system_prompt("S", client="openai_compatible", envelope=True) == "S"
    assert runner.effective_system_prompt("S", client=None, envelope=True) == "S"


def test_hashes_cover_the_prompts_each_client_is_sent(minimal_cfg, make_episode):
    cfg = _with_providers(minimal_cfg)
    ep = make_episode(n_windows=1)
    hashes = runner.precompute_prompt_hashes(cfg, [ep], system_prompt="S")
    plain = runner._build_user_prompt(ep, ep.windows[0], total_windows=1)
    shaped = plain + parsing.JSON_OBJECT_ADS_INSTRUCTION
    temp = cfg.run.temperature
    assert hashes[("m1", ep.ep_id, 0, 0)] == hash_prompt(
        system_prompt="S", user_prompt=shaped, model="m1", temperature=temp)
    assert hashes[("claude-x", ep.ep_id, 0, 0)] == hash_prompt(
        system_prompt="S" + parsing.ANTHROPIC_JSON_FORMAT_INSTRUCTION,
        user_prompt=shaped, model="claude-x", temperature=temp)
    assert hashes[("jev-latest", ep.ep_id, 0, 0)] == hash_prompt(
        system_prompt="S", user_prompt=plain, model="jev-latest", temperature=temp)


def test_reconstruct_follows_the_record_flag(tmp_path, write_corpus_episode):
    ep = load_episode(write_corpus_episode(tmp_path))
    plain = runner._build_user_prompt(ep, ep.windows[0], total_windows=1)
    base = {"episode_id": ep.ep_id, "window_index": 0}
    # A record written before the instruction existed has no flag.
    assert runner.reconstruct_user_prompt(base, corpus_dir=tmp_path) == plain
    assert runner.reconstruct_user_prompt(
        {**base, "json_object_envelope": True}, corpus_dir=tmp_path,
    ) == plain + parsing.JSON_OBJECT_ADS_INSTRUCTION


def test_wrapped_array_is_clean_only_when_it_was_asked_for():
    assert compliance_score("json_object_ads_key") == 0.85
    assert compliance_score("json_object_ads_key", envelope_requested=True) == 1.0
    assert compliance_score("json_array_direct", envelope_requested=True) == 1.0
    # Other wrappers stay deviations: the instruction names the "ads" key.
    assert compliance_score("json_object_segments_key", envelope_requested=True) == 0.85
    assert compliance_score("json_object_single_ad", envelope_requested=True) == 0.7


def test_run_sends_and_records_the_shaped_prompts(
        tmp_path, minimal_cfg, make_episode, pricing_snapshot, monkeypatch):
    cfg = _with_providers(minimal_cfg)
    ep = make_episode(n_windows=1)
    sent = {}

    async def fake_call(**kwargs):
        sent[kwargs["model_id"]] = (kwargs["system_prompt"], kwargs["user_prompt"])
        return runner.llm.LLMResponse(
            text='{"ads": []}', input_tokens=1, output_tokens=1,
            json_format_used="native", underlying_provider="p")

    monkeypatch.setattr(runner.llm, "call_with_retry", fake_call)
    paths = runner.RunPaths.for_root(tmp_path / "results")
    asyncio.run(runner.run(
        cfg, [ep], paths=paths, pricing_snapshot=pricing_snapshot, system_prompt="S"))

    plain = runner._build_user_prompt(ep, ep.windows[0], total_windows=1)
    shaped = plain + parsing.JSON_OBJECT_ADS_INSTRUCTION
    assert sent["m1"] == ("S", shaped)
    assert sent["claude-x"] == ("S" + parsing.ANTHROPIC_JSON_FORMAT_INSTRUCTION, shaped)
    assert sent["jev-latest"] == ("S", plain)

    by_model = {}
    for rec in read_jsonl(paths.calls_jsonl):
        by_model.setdefault(rec["model"], rec)
    assert by_model["m1"]["json_object_envelope"] is True
    assert by_model["m1"]["compliance_score"] == 1.0
    assert by_model["jev-latest"]["json_object_envelope"] is False
    # The stored hash verifies against the prompts that were sent.
    for model, (system, user) in sent.items():
        assert by_model[model]["prompt_hash"] == hash_prompt(
            system_prompt=system, user_prompt=user, model=model,
            temperature=cfg.run.temperature)
