# Text pattern matcher at catalog scale

## Machine

- CPU: Intel(R) Xeon(R) 6527P
- Cores: 8
- RAM: 15.6 GiB
- OS: Linux 6.8.0-149-generic
- Python: 3.12.3
- scikit-learn: 1.9.1 (numpy 1.26.4, scipy 1.17.1, rapidfuzz 3.14.6)

Seed: 1234. Match times are the median of the repeats per transcript (repeats: 1000: 3, 10000: 3, 50000: 3).

## Matcher load and memory

| Patterns | Load total (s) | DB fetch (s) | Vectorizer fit and buckets (s) | Vocabulary terms | RSS before load (MiB) | RSS after load (MiB) | Peak RSS (MiB) | Status |
|---|---|---|---|---|---|---|---|---|
| 1000 | 1.155 | 0.017 | 1.138 | 28701 | 173.0 | 252.4 | 277.0 | finished |
| 10000 | 4.984 | 0.265 | 4.719 | 103741 | 174.0 | 339.4 | 440.1 | finished |
| 50000 | 17.58 | 1.191 | 16.389 | 302956 | 174.3 | 672.1 | 1034.1 | finished |

## Match time per episode

Split: catalog refresh (catalog version check, plus the database fetch and change check when the version moved), TF-IDF window scoring, fuzzy phrase search, other (filtering, merge, boundary refinement).

| Patterns | Transcript | Transcript length (characters) | Total (s) | Catalog refresh (s) | TF-IDF scoring (s) | Fuzzy phrase (s) | Other (s) | Matches |
|---|---|---|---|---|---|---|---|---|
| 1000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.09 | 0.0 | 0.038 | 0.05 | 0.003 | 0 |
| 1000 | ep-andy-and-ari-e774e8022fab | 68780 | 0.284 | 0.0 | 0.106 | 0.176 | 0.003 | 3 |
| 1000 | ep-drink-champs-30c9a2d49f13 | 215448 | 0.916 | 0.0 | 0.372 | 0.468 | 0.076 | 23 |
| 10000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.471 | 0.0 | 0.11 | 0.364 | 0.017 | 0 |
| 10000 | ep-andy-and-ari-e774e8022fab | 68780 | 1.504 | 0.0 | 0.258 | 1.2 | 0.019 | 9 |
| 10000 | ep-drink-champs-30c9a2d49f13 | 215448 | 5.084 | 0.0 | 0.517 | 3.629 | 0.885 | 110 |
| 50000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 1.673 | 0.0 | 0.282 | 1.233 | 0.051 | 0 |
| 50000 | ep-andy-and-ari-e774e8022fab | 68780 | 5.19 | 0.0 | 0.286 | 4.78 | 0.087 | 54 |
| 50000 | ep-drink-champs-30c9a2d49f13 | 215448 | 20.109 | 0.0 | 0.621 | 15.28 | 4.227 | 503 |

## Patterns that survive filtering

Target feed: podcast example-podcast-0 in network example-network-0, tags business and technology, language en.

| Patterns loaded | After scope and tags | After language |
|---|---|---|
| 1000 | 777 | 749 |
| 10000 | 7791 | 7379 |
| 50000 | 39120 | 37128 |

## Catalog mix

| Patterns | Sponsors | Global community | Network local | Podcast local | With language | Text chars min / median / mean / max | Seed text chars median / mean |
|---|---|---|---|---|---|---|---|
| 1000 | 200 | 904 | 47 | 49 | 37 | 155 / 541 / 645.8 / 1668 | 555 / 654.1 |
| 10000 | 2000 | 9042 | 475 | 483 | 516 | 100 / 545 / 651.5 / 1668 | 555 / 654.1 |
| 50000 | 10000 | 45018 | 2493 | 2489 | 2515 | 100 / 545 / 648.9 / 1668 | 555 / 654.1 |
