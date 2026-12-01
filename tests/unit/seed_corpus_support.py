"""Seed patterns, corpus transcripts and labelled-ad coverage for matcher comparisons."""
import json
from pathlib import Path

from transcriber.segments import drop_loop_cues, find_loop_runs
from utils.time import parse_timestamp

REPO = Path(__file__).resolve().parents[2]
SEED_DIR = REPO / 'patterns' / 'community'
CORPUS = REPO / 'benchmarks' / 'llm' / 'data' / 'corpus'


def seed_catalog():
    """(sponsors by name with merged aliases and tags, seed pattern dicts)."""
    sponsors, patterns = {}, []
    for path in sorted(SEED_DIR.glob('*.json')):
        if path.name == 'index.json':
            continue
        patterns.append(json.loads(path.read_text(encoding='utf-8')))
    for seed in patterns:
        row = sponsors.setdefault(seed['sponsor'], {'aliases': [], 'tags': []})
        for alias in seed.get('sponsor_aliases') or []:
            if alias not in row['aliases']:
                row['aliases'].append(alias)
        for tag in seed.get('sponsor_tags') or []:
            if tag not in row['tags']:
                row['tags'].append(tag)
    return sponsors, patterns


def load_seed_patterns(db) -> int:
    """Write the seed patterns into db as community patterns; returns how many."""
    sponsors, seeds = seed_catalog()
    ids = {}
    for name, row in sponsors.items():
        existing = db.get_known_sponsor_by_name(name)
        if existing:
            aliases = sorted({*json.loads(existing['aliases'] or '[]'), *row['aliases']})
            with db.transaction() as conn:
                conn.execute('UPDATE known_sponsors SET aliases = ? WHERE id = ?',
                             (json.dumps(aliases), existing['id']))
            ids[name] = existing['id']
        else:
            ids[name] = db.create_known_sponsor(name, aliases=row['aliases'], tags=row['tags'])
    for seed in seeds:
        db.create_ad_pattern(
            scope=seed['scope'], text_template=seed['text_template'],
            sponsor_id=ids[seed['sponsor']],
            intro_variants=seed['intro_variants'], outro_variants=seed['outro_variants'],
            duration=seed.get('avg_duration'), created_by='community', source='community',
            source_language=seed.get('source_language'), category=seed.get('category'))
    return len(seeds)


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


def _union(spans):
    merged = []
    for lo, hi in sorted(spans):
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return merged


def coverage(matches, ads) -> tuple[float, float]:
    """(labelled-ad seconds, non-ad seconds) covered by the union of match spans."""
    covered = _union((m.start, m.end) for m in matches if m.end > m.start)
    ad_union = _union(ads)
    total = sum(hi - lo for lo, hi in covered)
    on_ads = sum(max(0.0, min(hi, ahi) - max(lo, alo))
                 for lo, hi in covered for alo, ahi in ad_union)
    return round(on_ads, 3), round(total - on_ads, 3)
