import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import catalog  # noqa: E402


def test_tiny_run(tmp_path):
    cmd = [sys.executable, str(HERE / "run_benchmark.py"), "--sizes", "50", "--repeats", "1",
           "--transcripts", "ep-ai-cloud-essentials-e8dc897fbd6b", "--profile-size", "0",
           "--out-dir", str(tmp_path)]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=300)
    report = json.loads((tmp_path / "results.json").read_text())
    run = report["sizes"][0]
    assert run["complete"] and run["status"] == "finished"
    assert run["load"]["patterns_loaded"] == 50
    assert run["filtering"]["after_scope_and_tags"] <= 50
    median = run["episodes"][0]["median"]
    assert median["total_s"] > 0
    assert "tfidf_scoring_s" in median and "fuzzy_phrase_s" in median
    assert (tmp_path / "results.md").read_text().startswith("# Text pattern matcher")


def test_catalog_is_reproducible_and_varied():
    _, first = catalog.build_catalog(60, seed=7)
    _, again = catalog.build_catalog(60, seed=7)
    assert first == again
    assert len({p["text_template"] for p in first}) > 50
    assert all(p["sponsor"].startswith("Acme-") for p in first)
