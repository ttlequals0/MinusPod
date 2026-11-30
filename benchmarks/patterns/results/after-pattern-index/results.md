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

First load builds the index and stores it in the data directory; a second worker then loads the stored index in a fresh process (stored load). Index columns: distinct hashed n-grams used by any pattern.

| Patterns | Load total (s) | DB fetch (s) | Index build and buckets (s) | Index columns | Stored load total (s) | Stored index load (s) | Stored load peak RSS (MiB) | Index file (MiB) | RSS before load (MiB) | RSS after load (MiB) | Peak RSS (MiB) | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1000 | 0.136 | 0.018 | 0.118 | 32885 | 0.084 | 0.067 | 248.1 | 2.0 | 237.6 | 250.5 | 273.3 | finished |
| 10000 | 1.474 | 0.186 | 1.288 | 133082 | 0.573 | 0.413 | 358.4 | 19.9 | 238.3 | 363.1 | 407.4 | finished |
| 50000 | 10.704 | 2.332 | 8.372 | 354104 | 6.902 | 4.598 | 843.1 | 99.0 | 238.9 | 797.4 | 962.3 | finished |

## Match time per episode

Split: catalog refresh (catalog version check, plus the database fetch and change check when the version moved), content window scoring, fuzzy phrase search, other (filtering, merge, boundary refinement).

| Patterns | Transcript | Transcript length (characters) | Total (s) | Catalog refresh (s) | Content scoring (s) | Fuzzy phrase (s) | Other (s) | Matches |
|---|---|---|---|---|---|---|---|---|
| 1000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.097 | 0.0 | 0.034 | 0.051 | 0.001 | 0 |
| 1000 | ep-andy-and-ari-e774e8022fab | 68780 | 0.324 | 0.0 | 0.146 | 0.149 | 0.004 | 3 |
| 1000 | ep-drink-champs-30c9a2d49f13 | 215448 | 0.944 | 0.0 | 0.416 | 0.461 | 0.073 | 25 |
| 10000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.409 | 0.0 | 0.117 | 0.28 | 0.016 | 0 |
| 10000 | ep-andy-and-ari-e774e8022fab | 68780 | 1.359 | 0.0 | 0.232 | 1.075 | 0.025 | 9 |
| 10000 | ep-drink-champs-30c9a2d49f13 | 215448 | 5.014 | 0.0 | 0.809 | 3.384 | 0.826 | 113 |
| 50000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 2.605 | 0.0 | 0.908 | 1.571 | 0.115 | 0 |
| 50000 | ep-andy-and-ari-e774e8022fab | 68780 | 8.189 | 0.0 | 1.85 | 6.156 | 0.183 | 54 |
| 50000 | ep-drink-champs-30c9a2d49f13 | 215448 | 32.079 | 0.0 | 4.898 | 19.932 | 7.115 | 505 |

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
