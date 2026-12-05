"""Corpus transcripts and labelled ad spans for matcher comparisons."""
import json
from pathlib import Path

from transcriber.segments import drop_loop_cues, find_loop_runs
from utils.time import parse_timestamp

REPO = Path(__file__).resolve().parents[2]
CORPUS = REPO / 'benchmarks' / 'llm' / 'data' / 'corpus'


def corpus_episodes():
    return sorted(p for p in CORPUS.iterdir() if (p / 'segments.json').exists())


def load_segments(episode: Path) -> list[dict]:
    """Segments as the pipeline hands them to the matcher: loop cues dropped."""
    segments = json.loads((episode / 'segments.json').read_text(encoding='utf-8'))
    return drop_loop_cues(segments, find_loop_runs(segments))


def truth_spans(episode: Path) -> list[tuple[float, float]]:
    """Labelled ad (start, end) seconds from truth.txt; commented blocks are not ads."""
    spans, start = [], None
    for line in (episode / 'truth.txt').read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line.startswith('start:'):
            start = parse_timestamp(line.split(':', 1)[1])
        elif line.startswith('end:') and start is not None:
            spans.append((start, parse_timestamp(line.split(':', 1)[1])))
            start = None
    return spans
