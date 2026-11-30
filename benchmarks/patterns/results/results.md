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
| 1000 | 0.914 | 0.046 | 0.868 | 28701 | 52.6 | 150.2 | 177.9 | finished |
| 10000 | 3.404 | 0.158 | 3.246 | 103741 | 53.5 | 243.3 | 332.9 | finished |
| 50000 | 14.92 | 0.92 | 14.0 | 302956 | 54.1 | 588.5 | 997.7 | finished |

## Match time per episode

Split: catalog refresh (database fetch and change check, done on every call), TF-IDF window scoring, fuzzy phrase search, other (filtering, merge, boundary refinement).

| Patterns | Transcript | Transcript length (characters) | Total (s) | Catalog refresh (s) | TF-IDF scoring (s) | Fuzzy phrase (s) | Other (s) | Matches |
|---|---|---|---|---|---|---|---|---|
| 1000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.24 | 0.013 | 0.025 | 0.201 | 0.001 | 0 |
| 1000 | ep-andy-and-ari-e774e8022fab | 68780 | 0.834 | 0.018 | 0.101 | 0.688 | 0.008 | 3 |
| 1000 | ep-drink-champs-30c9a2d49f13 | 215448 | 2.322 | 0.016 | 0.329 | 1.901 | 0.07 | 23 |
| 10000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 2.141 | 0.137 | 0.042 | 1.944 | 0.023 | 0 |
| 10000 | ep-andy-and-ari-e774e8022fab | 68780 | 7.223 | 0.142 | 0.112 | 6.898 | 0.037 | 9 |
| 10000 | ep-drink-champs-30c9a2d49f13 | 215448 | 16.844 | 0.145 | 0.413 | 15.611 | 0.688 | 110 |
| 50000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 10.607 | 0.878 | 0.223 | 9.414 | 0.074 | 0 |
| 50000 | ep-andy-and-ari-e774e8022fab | 68780 | 34.485 | 0.837 | 0.285 | 33.311 | 0.109 | 54 |
| 50000 | ep-drink-champs-30c9a2d49f13 | 215448 | 84.088 | 0.898 | 0.642 | 78.439 | 3.88 | 503 |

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
