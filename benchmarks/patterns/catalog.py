"""Synthetic pattern catalog derived from the community seed patterns."""
import json
import random
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SEED_DIR = REPO / "patterns" / "community"
PATTERNS_PER_SPONSOR = 5
NETWORKS = 20
PODCASTS = 50
TARGET_FEED = {"podcast_id": "example-podcast-0", "network_id": "example-network-0",
               "tags": {"business", "technology"}, "language": "en"}

# Share of patterns by scope: global community 90%, network local 5%, podcast local 5%.
GLOBAL_SHARE = 0.90
NETWORK_SHARE = 0.05
LANGUAGES = [("es", 0.03), ("fr", 0.02)]


def load_seeds():
    seeds = []
    for path in sorted(SEED_DIR.glob("*.json")):
        if path.name == "index.json":
            continue
        seeds.append(json.loads(path.read_text(encoding="utf-8")))
    return seeds


def _rename(text, names, new_name):
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(re.escape(name), new_name, text, flags=re.IGNORECASE)
    return text


def _reorder(text, rng):
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    if len(sentences) > 2:
        rng.shuffle(sentences)
    return " ".join(sentences)


def build_catalog(size, seed=1234):
    """Return (sponsors, patterns): sponsors are dicts with name and tags, patterns carry a sponsor name."""
    rng = random.Random(seed)
    seeds = load_seeds()
    sponsors, patterns = [], []
    sponsor_count = -(-size // PATTERNS_PER_SPONSOR)
    for s in range(sponsor_count):
        base = seeds[rng.randrange(len(seeds))]
        name = f"Acme-{s + 1:04d}"
        sponsors.append({"name": name, "tags": base.get("sponsor_tags") or []})
        old_names = [base["sponsor"], *base.get("sponsor_aliases", [])]
        for _ in range(PATTERNS_PER_SPONSOR):
            if len(patterns) == size:
                break
            roll = rng.random()
            if roll < GLOBAL_SHARE:
                scope, source, podcast_id, network_id = "global", "community", None, None
            elif roll < GLOBAL_SHARE + NETWORK_SHARE:
                scope, source, podcast_id = "network", "local", None
                network_id = f"example-network-{rng.randrange(NETWORKS)}"
            else:
                scope, source, network_id = "podcast", "local", None
                podcast_id = f"example-podcast-{rng.randrange(PODCASTS)}"
            language = None
            lang_roll = rng.random()
            for code, share in LANGUAGES:
                if lang_roll < share:
                    language = code
                    break
                lang_roll -= share
            intros = [_rename(v, old_names, name) for v in base["intro_variants"]]
            outros = [_rename(v, old_names, name) for v in base["outro_variants"]]
            rng.shuffle(intros)
            rng.shuffle(outros)
            patterns.append({
                "sponsor": name,
                "scope": scope,
                "source": source,
                "created_by": "community" if source == "community" else "user",
                "podcast_id": podcast_id,
                "network_id": network_id,
                "source_language": language,
                "category": base.get("category"),
                "text_template": _reorder(_rename(base["text_template"], old_names, name), rng),
                "intro_variants": intros,
                "outro_variants": outros,
                "duration": base.get("avg_duration"),
            })
    return sponsors, patterns


def write_catalog(db, sponsors, patterns):
    """Insert through the app's own schema and insert helper."""
    with db.transaction() as conn:
        ids = {}
        for sp in sponsors:
            cur = conn.execute(
                "INSERT INTO known_sponsors (name, tags, origin) VALUES (?, ?, 'community')",
                (sp["name"], json.dumps(sp["tags"])))
            ids[sp["name"]] = cur.lastrowid
        for p in patterns:
            db._create_ad_pattern_conn(
                conn, p["scope"], p["text_template"], sponsor_id=ids[p["sponsor"]],
                podcast_id=p["podcast_id"], network_id=p["network_id"],
                intro_variants=p["intro_variants"], outro_variants=p["outro_variants"],
                duration=p["duration"], created_by=p["created_by"], source=p["source"],
                source_language=p["source_language"], category=p["category"])


def mix_summary(patterns):
    n = len(patterns)
    count = lambda pred: sum(1 for p in patterns if pred(p))  # noqa: E731
    lengths = sorted(len(p["text_template"]) for p in patterns)
    seed_lengths = sorted(len(s["text_template"]) for s in load_seeds())
    return {
        "patterns": n,
        "sponsors": len({p["sponsor"] for p in patterns}),
        "global_community": count(lambda p: p["scope"] == "global"),
        "network_local": count(lambda p: p["scope"] == "network"),
        "podcast_local": count(lambda p: p["scope"] == "podcast"),
        "with_language": count(lambda p: p["source_language"]),
        "text_chars_min": lengths[0],
        "text_chars_median": lengths[n // 2],
        "text_chars_max": lengths[-1],
        "text_chars_mean": round(sum(lengths) / n, 1),
        "seed_chars_median": seed_lengths[len(seed_lengths) // 2],
        "seed_chars_mean": round(sum(seed_lengths) / len(seed_lengths), 1),
    }
