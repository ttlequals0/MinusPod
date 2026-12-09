# Pattern matcher benchmark

Measures `TextPatternMatcher` at catalog scale: 1,000, 10,000 and 50,000 patterns. It reports each cost separately.

| Measure | Unit | How |
|---|---|---|
| Matcher load | s | `_ensure_initialized`, split into database fetch and vectorizer fit plus bucket vectors (and the index cache write) |
| Load from saved index | s | a second `_ensure_initialized` on the unchanged catalog, which reads the index cache instead of fitting |
| Match time per episode | s | `find_matches`, split into catalog refresh, TF-IDF window scoring, fuzzy phrase search and the rest |
| Memory | MiB | `VmHWM` (peak resident) of a fresh child process per size, plus RSS before and after load |
| Surviving patterns | count | patterns left after scope filtering, then after language filtering |

Match time is the median of the repeats (default 3). Load time and memory are single measurements per size, so treat small differences in them as noise.

## Synthetic catalog

Built at run time from the patterns in an AdSieve mirror `catalog.json` (`--catalog PATH`, required) with a fixed random seed (default 1234). Nothing is written to a tracked file.

- 5 patterns per generated sponsor (`Acme-0001`, `Acme-0002`, ...), each derived from one random seed pattern. The seed's sponsor name and aliases are replaced in the text, intro variants and outro variants.
- Sentence order in the text is shuffled per pattern; variant order is shuffled too. Text length stays close to the seeds (the report prints both distributions).
- Each pattern has as many intro and outro variants as the seed it copies, so the variant counts match the seeds.
- Scope mix: 90% global community patterns, 5% network-scoped local patterns, 5% podcast-scoped local patterns. About 5% carry a source language (3% `es`, 2% `fr`).
- Target feed for filtering: podcast `example-podcast-0`, network `example-network-0`, language `en`.

The catalog is written into a temporary SQLite database through the app's own schema code and insert helper, and the real matcher reads it back. Transcripts are `segments.json` files from `benchmarks/llm/data/corpus` (default: three episodes of about 16,000, 69,000 and 215,000 characters). Loop cues are dropped from the segments before matching, as the pipeline does; that changes nothing on the three default transcripts.

## Run

From the repo root, with the project venv:

```
.venv/bin/python benchmarks/patterns/run_benchmark.py --catalog /path/to/catalog.json
.venv/bin/python benchmarks/patterns/run_benchmark.py --catalog /path/to/catalog.json --sizes 10000 --repeats 1
```

Sizes you pass replace those entries in `results/results.json`; other sizes are kept. Output: `results/results.json`, `results/results.md`, and a `cProfile` of one match at the 10,000 size in `results/profile-10000.txt` (`--profile-size`).

A size that has not finished after `--timeout` seconds (default 1800) is stopped and recorded with how far it got.

Linux only (reads `/proc`). Full default run takes about 9 minutes on the machine listed in the results; 50,000 patterns take about 7 minutes of that.

## Test

```
PYTHONPATH=src .venv/bin/python -m pytest benchmarks/patterns -q
```

Runs the benchmark at 50 patterns on one short transcript and checks that the catalog is reproducible. CI runs only `tests/`, like the other benchmark suites, so this is not part of the CI gate.

## Reading the results

Match counts rise with catalog size because near-duplicate copies of one seed all match the same real ad read. Read them as extra work in the merge and refine stages, not as accuracy.

## Results

| Directory | What it is |
|---|---|
| `results/` | Baseline: before each distinct phrase was searched once per transcript |
| `results/after-phrase-reuse/` | After that change, same machine, seed and transcripts; the matches found are identical |
| `results/after-catalog-version/` | After the matcher stopped rereading an unchanged pattern catalog on every episode; the match counts are identical to `after-phrase-reuse` |

Each synthetic sponsor has 5 patterns copied from one seed, so their intro and outro variants repeat exactly and the shared search removes most of the work. In the 197 seed patterns only 15 of 602 phrase searches repeat, so a real catalog gains much less than this benchmark shows. The benchmark now imports the loop-cue code, so its "RSS before load" is about 120 MiB higher than in the baseline run; compare load and peak memory by their growth, not their absolute values.
