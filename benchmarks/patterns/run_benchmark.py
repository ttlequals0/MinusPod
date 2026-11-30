"""Benchmark the text pattern matcher against a synthetic catalog.

Parent mode builds a SQLite database per size and runs a fresh child process
per size so memory readings do not carry over. Child mode does the measuring.
"""
import argparse
import cProfile
import json
import logging
import os
import platform
import pstats
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "src"))

import catalog  # noqa: E402
from transcriber.segments import drop_loop_cues, find_loop_runs  # noqa: E402

CORPUS = REPO / "benchmarks" / "llm" / "data" / "corpus"
DEFAULT_TRANSCRIPTS = [
    "ep-ai-cloud-essentials-e8dc897fbd6b",
    "ep-andy-and-ari-e774e8022fab",
    "ep-drink-champs-30c9a2d49f13",
]
SIZE_TIMEOUT_S = 1800


def rss_mib(field):
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(field + ":"):
            return round(int(line.split()[1]) / 1024, 1)
    return None


def machine_info():
    cpu = next((line.split(":", 1)[1].strip() for line in
                Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")), "unknown")
    mem_kib = next(int(line.split()[1]) for line in
                   Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemTotal"))
    import numpy
    import rapidfuzz
    import scipy
    import sklearn
    return {
        "cpu": cpu, "cores": os.cpu_count(), "ram_gib": round(mem_kib / 1024 / 1024, 1),
        "os": f"{platform.system()} {platform.release()}", "python": platform.python_version(),
        "scikit_learn": sklearn.__version__, "numpy": numpy.__version__,
        "scipy": scipy.__version__, "rapidfuzz": rapidfuzz.__version__,
    }


def load_segments(name):
    """Segments as the pipeline hands them to the matcher: loop cues dropped."""
    segments = json.loads((CORPUS / name / "segments.json").read_text(encoding="utf-8"))
    return drop_loop_cues(segments, find_loop_runs(segments))


def timed(obj, name, bucket):
    """Wrap obj.name so each call adds its seconds to bucket[name]."""
    inner = getattr(obj, name)

    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        try:
            return inner(*args, **kwargs)
        finally:
            bucket[name] = bucket.get(name, 0.0) + time.perf_counter() - start
    setattr(obj, name, wrapper)


def run_stored_load(args):
    """A later worker on the same data directory: load the stored index, report time and peak memory."""
    from database import Database
    import text_pattern_matcher as tpm

    logging.disable(logging.CRITICAL)
    db = Database(data_dir=args.data_dir)
    load = {}
    timed(db, "get_ad_patterns", load)
    start = time.perf_counter()
    tpm.TextPatternMatcher(db=db)._ensure_initialized()
    total = time.perf_counter() - start
    index_file = Path(args.data_dir) / tpm.INDEX_FILE
    Path(args.out).write_text(json.dumps({
        "stored_total_s": round(total, 3),
        "stored_index_s": round(total - load.get("get_ad_patterns", 0.0), 3),
        "stored_peak_rss_mib": rss_mib("VmHWM"),
        "index_file_mib": round(index_file.stat().st_size / 2**20, 1) if index_file.exists() else None,
    }))


def run_child(args):
    from database import Database
    import text_pattern_matcher as tpm

    logging.disable(logging.CRITICAL)
    out_path = Path(args.out)
    result = {"size": args.size, "peak_rss_mib": None, "complete": False}

    def save():
        result["peak_rss_mib"] = rss_mib("VmHWM")
        out_path.write_text(json.dumps(result, indent=2))

    db = Database(data_dir=args.data_dir)
    result["baseline_rss_mib"] = rss_mib("VmRSS")
    save()

    load = {}
    timed(db, "get_ad_patterns", load)
    matcher = tpm.TextPatternMatcher(db=db)
    start = time.perf_counter()
    matcher._ensure_initialized()
    load["total"] = time.perf_counter() - start
    result["load"] = {
        "total_s": round(load["total"], 3),
        "db_fetch_s": round(load.get("get_ad_patterns", 0.0), 3),
        "vectorizer_and_buckets_s": round(load["total"] - load.get("get_ad_patterns", 0.0), 3),
        "patterns_loaded": len(matcher._patterns),
        "index_columns": len(matcher._index.columns),
    }
    result["after_load_rss_mib"] = rss_mib("VmRSS")
    save()

    feed = catalog.TARGET_FEED
    scoped = matcher._filter_patterns_by_scope(feed["podcast_id"], feed["network_id"], feed["tags"])
    langed = [p for p in scoped if not p.source_language or p.source_language == feed["language"]]
    result["filtering"] = {"loaded": len(matcher._patterns), "after_scope_and_tags": len(scoped),
                           "after_language": len(langed)}
    save()

    result["episodes"] = []
    for name in args.transcripts:
        segments = load_segments(name)
        chars = len(matcher._concat_segments(segments)[0])
        runs = []
        for _ in range(args.repeats):
            parts = {}
            timed(matcher, "_find_content_matches", parts)
            timed(matcher, "_find_phrase_matches", parts)
            timed(db, "get_ad_patterns", parts)
            timed(db, "get_pattern_catalog_version", parts)
            timed(matcher, "_matching_pattern_snapshot", parts)
            start = time.perf_counter()
            matches = matcher.find_matches(segments, podcast_id=feed["podcast_id"],
                                           network_id=feed["network_id"],
                                           podcast_tags=feed["tags"], language=feed["language"])
            total = time.perf_counter() - start
            for attr in ("_find_content_matches", "_find_phrase_matches", "_matching_pattern_snapshot"):
                matcher.__dict__.pop(attr, None)
            db.__dict__.pop("get_ad_patterns", None)
            db.__dict__.pop("get_pattern_catalog_version", None)
            refresh = (parts.get("get_ad_patterns", 0.0) + parts.get("get_pattern_catalog_version", 0.0)
                       + parts.get("_matching_pattern_snapshot", 0.0))
            tfidf = parts.get("_find_content_matches", 0.0)
            fuzzy = parts.get("_find_phrase_matches", 0.0)
            runs.append({"total_s": total, "catalog_refresh_s": refresh, "tfidf_scoring_s": tfidf,
                         "fuzzy_phrase_s": fuzzy, "other_s": total - refresh - tfidf - fuzzy,
                         "matches": len(matches)})
        result["episodes"].append({
            "transcript": name, "chars": chars, "segments": len(segments), "repeats": args.repeats,
            "median": {k: round(statistics.median(r[k] for r in runs), 3) for k in runs[0]},
            "runs": [{k: round(v, 3) for k, v in r.items()} for r in runs],
        })
        save()

    if args.profile:
        segments = load_segments(args.transcripts[-1])
        profiler = cProfile.Profile()
        profiler.runcall(matcher.find_matches, segments, podcast_id=feed["podcast_id"],
                         network_id=feed["network_id"], podcast_tags=feed["tags"],
                         language=feed["language"])
        stats = pstats.Stats(profiler)
        stats.strip_dirs().sort_stats("cumulative")
        Path(args.profile).write_text(_profile_text(stats, args.transcripts[-1]))

    result["complete"] = True
    save()


def _profile_text(stats, transcript):
    import io
    buf = io.StringIO()
    stats.stream = buf
    stats.print_stats(25)
    return f"find_matches on {transcript}, sorted by cumulative time\n{buf.getvalue()}"


def run_size(size, args):
    _, patterns = catalog.build_catalog(size, seed=args.seed)
    summary = catalog.mix_summary(patterns)
    with tempfile.TemporaryDirectory(prefix="patbench-") as tmp:
        build_start = time.perf_counter()
        # The app's database is a singleton, so build it in a throwaway process state.
        build = subprocess.run(
            [sys.executable, str(HERE / "run_benchmark.py"), "--build", tmp, "--size", str(size),
             "--seed", str(args.seed)], capture_output=True, text=True)
        if build.returncode:
            raise RuntimeError(build.stderr[-2000:])
        out = Path(tmp) / "result.json"
        cmd = [sys.executable, str(HERE / "run_benchmark.py"), "--child", "--data-dir", tmp,
               "--size", str(size), "--out", str(out), "--repeats", str(args.repeats),
               "--transcripts", *args.transcripts]
        if args.profile_size == size:
            cmd += ["--profile", str(args.out_dir / f"profile-{size}.txt")]
        wall = time.perf_counter()
        status = "finished"
        try:
            proc = subprocess.run(cmd, timeout=args.timeout, capture_output=True, text=True)
            if proc.returncode:
                status = f"child failed: {proc.stderr[-500:]}"
        except subprocess.TimeoutExpired:
            status = f"stopped after {args.timeout} s without finishing"
        result = json.loads(out.read_text()) if out.exists() else {"size": size, "complete": False}
        stored = Path(tmp) / "stored.json"
        subprocess.run([sys.executable, str(HERE / "run_benchmark.py"), "--stored-load", "--data-dir", tmp,
                        "--out", str(stored)], timeout=args.timeout, capture_output=True, text=True)
        if stored.exists() and result.get("load"):
            result["load"].update(json.loads(stored.read_text()))
        result["status"] = status
        result["wall_s"] = round(time.perf_counter() - wall, 1)
        result["catalog_build_s"] = round(wall - build_start, 1)
        result["mix"] = summary
        return result


def build_db(args):
    from database import Database
    db = Database(data_dir=args.build)
    sponsors, patterns = catalog.build_catalog(args.size, seed=args.seed)
    catalog.write_catalog(db, sponsors, patterns)


def render_markdown(report):
    m = report["machine"]
    lines = ["# Text pattern matcher at catalog scale", "",
             "## Machine", "",
             f"- CPU: {m['cpu']}", f"- Cores: {m['cores']}", f"- RAM: {m['ram_gib']} GiB",
             f"- OS: {m['os']}", f"- Python: {m['python']}",
             f"- scikit-learn: {m['scikit_learn']} (numpy {m['numpy']}, scipy {m['scipy']}, "
             f"rapidfuzz {m['rapidfuzz']})", "",
             f"Seed: {report['seed']}. Match times are the median of the repeats per transcript "
             f"(repeats: {', '.join(f'{r['size']}: {r['repeats']}' for r in report['sizes'])}).", "",
             "## Matcher load and memory", "",
             "First load builds the index and stores it in the data directory; a second worker then loads the "
             "stored index in a fresh process (stored load). Index columns: distinct hashed n-grams used by any pattern.", "",
             "| Patterns | Load total (s) | DB fetch (s) | Index build and buckets (s) | Index columns | Stored load total (s) | Stored index load (s) | Stored load peak RSS (MiB) | Index file (MiB) | RSS before load (MiB) | RSS after load (MiB) | Peak RSS (MiB) | Status |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in report["sizes"]:
        ld = r.get("load")
        if ld:
            lines.append(f"| {r['size']} | {ld['total_s']} | {ld['db_fetch_s']} | {ld['vectorizer_and_buckets_s']} | "
                         f"{ld['index_columns']} | {ld.get('stored_total_s', 'n/a')} | {ld.get('stored_index_s', 'n/a')} | "
                         f"{ld.get('stored_peak_rss_mib', 'n/a')} | "
                         f"{ld.get('index_file_mib', 'n/a')} | {r['baseline_rss_mib']} | {r['after_load_rss_mib']} | "
                         f"{r['peak_rss_mib']} | {r['status']} |")
        else:
            lines.append(f"| {r['size']} | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a | {r.get('baseline_rss_mib', 'n/a')} | n/a | "
                         f"{r.get('peak_rss_mib', 'n/a')} | {r['status']} |")
    lines += ["", "## Match time per episode", "",
              "Split: catalog refresh (catalog version check, plus the database fetch and change check when the version moved), "
              "content window scoring, "
              "fuzzy phrase search, other (filtering, merge, boundary refinement).", "",
              "| Patterns | Transcript | Transcript length (characters) | Total (s) | Catalog refresh (s) | Content scoring (s) | Fuzzy phrase (s) | Other (s) | Matches |",
              "|---|---|---|---|---|---|---|---|---|"]
    for r in report["sizes"]:
        for e in r.get("episodes", []):
            med = e["median"]
            lines.append(f"| {r['size']} | {e['transcript']} | {e['chars']} | {med['total_s']} | "
                         f"{med['catalog_refresh_s']} | {med['tfidf_scoring_s']} | {med['fuzzy_phrase_s']} | "
                         f"{med['other_s']} | {int(med['matches'])} |")
    lines += ["", "## Patterns that survive filtering", "",
              "Target feed: podcast example-podcast-0 in network example-network-0, tags business and technology, language en.", "",
              "| Patterns loaded | After scope and tags | After language |", "|---|---|---|"]
    for r in report["sizes"]:
        f = r.get("filtering")
        if f:
            lines.append(f"| {f['loaded']} | {f['after_scope_and_tags']} | {f['after_language']} |")
    lines += ["", "## Catalog mix", "",
              "| Patterns | Sponsors | Global community | Network local | Podcast local | With language | Text chars min / median / mean / max | Seed text chars median / mean |",
              "|---|---|---|---|---|---|---|---|"]
    for r in report["sizes"]:
        x = r["mix"]
        lines.append(f"| {x['patterns']} | {x['sponsors']} | {x['global_community']} | {x['network_local']} | "
                     f"{x['podcast_local']} | {x['with_language']} | {x['text_chars_min']} / "
                     f"{x['text_chars_median']} / {x['text_chars_mean']} / {x['text_chars_max']} | "
                     f"{x['seed_chars_median']} / {x['seed_chars_mean']} |")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 50000])
    ap.add_argument("--transcripts", nargs="+", default=DEFAULT_TRANSCRIPTS)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--timeout", type=int, default=SIZE_TIMEOUT_S, help="seconds per size")
    ap.add_argument("--profile-size", type=int, default=10000)
    ap.add_argument("--out-dir", type=Path, default=HERE / "results")
    ap.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--stored-load", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--build", help=argparse.SUPPRESS)
    ap.add_argument("--data-dir", help=argparse.SUPPRESS)
    ap.add_argument("--size", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--out", help=argparse.SUPPRESS)
    ap.add_argument("--profile", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.build:
        return build_db(args)
    if args.child:
        return run_child(args)
    if args.stored_load:
        return run_stored_load(args)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    report = {"machine": machine_info(), "seed": args.seed, "sizes": []}
    previous = args.out_dir / "results.json"
    if previous.exists():
        report["sizes"] = [r for r in json.loads(previous.read_text())["sizes"]
                           if r["size"] not in args.sizes]
    for size in args.sizes:
        print(f"size {size} ...", flush=True)
        result = run_size(size, args)
        result["repeats"] = args.repeats
        report["sizes"] = sorted([*report["sizes"], result], key=lambda r: r["size"])
        (args.out_dir / "results.json").write_text(json.dumps(report, indent=2))
        (args.out_dir / "results.md").write_text(render_markdown(report))
    print(render_markdown(report))


if __name__ == "__main__":
    main()
