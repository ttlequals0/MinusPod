import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import catalog  # noqa: E402


def _write_mirror(path):
    patterns = [{
        "community_id": f"a1b2c3d4-0000-4000-8000-{i:012d}", "sponsor": f"Sponsor{i}", "sponsor_aliases": [],
        "sponsor_tags": ["technology"], "category": "sponsor", "avg_duration": 45.0,
        "text_template": (f"This episode is brought to you by Sponsor{i}. Go to sponsor{i}.example.com. "
                          f"Use code SHOW for 20 percent off. Sponsor{i} makes everything easier."),
        "intro_variants": [f"This episode is brought to you by Sponsor{i}."],
        "outro_variants": [f"Use code SHOW at sponsor{i}.example.com."],
    } for i in range(8)]
    path.write_text(json.dumps({"format_version": 1, "generated_at": "2026-01-01T00:00:00Z",
                                "patterns": patterns}))
    return path


def test_tiny_run(tmp_path):
    mirror = _write_mirror(tmp_path / "catalog.json")
    cmd = [sys.executable, str(HERE / "run_benchmark.py"), "--catalog", str(mirror), "--sizes", "50", "--repeats", "1",
           "--transcripts", "ep-ai-cloud-essentials-e8dc897fbd6b", "--profile-size", "0",
           "--out-dir", str(tmp_path / "out")]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=300)
    report = json.loads((tmp_path / "out" / "results.json").read_text())
    run = report["sizes"][0]
    assert run["complete"] and run["status"] == "finished"
    assert run["load"]["patterns_loaded"] == 50
    assert run["filtering"]["after_scope_and_tags"] <= 50
    median = run["episodes"][0]["median"]
    assert median["total_s"] > 0
    assert "tfidf_scoring_s" in median and "fuzzy_phrase_s" in median
    assert (tmp_path / "out" / "results.md").read_text().startswith("# Text pattern matcher")


def test_catalog_is_reproducible_and_varied(tmp_path):
    seeds = catalog.load_seeds(_write_mirror(tmp_path / "catalog.json"))
    _, first = catalog.build_catalog(60, seeds, seed=7)
    _, again = catalog.build_catalog(60, seeds, seed=7)
    assert first == again
    assert len({p["text_template"] for p in first}) > 50
    assert all(p["sponsor"].startswith("Acme-") for p in first)
