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
| 1000 | 0.928 | 0.012 | 0.916 | 28701 | 173.4 | 252.9 | 280.7 | finished |
| 10000 | 4.183 | 0.171 | 4.011 | 103741 | 174.3 | 336.6 | 442.3 | finished |
| 50000 | 20.206 | 1.474 | 18.732 | 302956 | 174.5 | 691.2 | 1120.2 | finished |

## Match time per episode

Split: catalog refresh (database fetch and change check, done on every call), TF-IDF window scoring, fuzzy phrase search, other (filtering, merge, boundary refinement).

| Patterns | Transcript | Chars (characters) | Total (s) | Catalog refresh (s) | TF-IDF scoring (s) | Fuzzy phrase (s) | Other (s) | Matches |
|---|---|---|---|---|---|---|---|---|
| 1000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.046 | 0.013 | 0.027 | 0.002 | 0.002 | 0 |
| 1000 | ep-andy-and-ari-e774e8022fab | 68780 | 0.131 | 0.015 | 0.105 | 0.007 | 0.005 | 0 |
| 1000 | ep-drink-champs-30c9a2d49f13 | 215448 | 0.315 | 0.014 | 0.278 | 0.015 | 0.008 | 4 |
| 10000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.364 | 0.197 | 0.059 | 0.017 | 0.027 | 0 |
| 10000 | ep-andy-and-ari-e774e8022fab | 68780 | 0.451 | 0.155 | 0.196 | 0.066 | 0.028 | 0 |
| 10000 | ep-drink-champs-30c9a2d49f13 | 215448 | 0.753 | 0.152 | 0.443 | 0.156 | 0.039 | 3 |
| 50000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 1.891 | 1.001 | 0.363 | 0.139 | 0.295 | 0 |
| 50000 | ep-andy-and-ari-e774e8022fab | 68780 | 2.494 | 0.942 | 0.376 | 0.399 | 0.177 | 0 |
| 50000 | ep-drink-champs-30c9a2d49f13 | 215448 | 2.702 | 1.067 | 0.775 | 0.807 | 0.094 | 4 |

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
