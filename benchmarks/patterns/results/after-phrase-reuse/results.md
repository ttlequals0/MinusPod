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
| 1000 | 1.812 | 0.045 | 1.767 | 28701 | 173.3 | 251.8 | 279.1 | finished |
| 10000 | 4.884 | 0.163 | 4.72 | 103741 | 174.3 | 341.8 | 435.2 | finished |
| 50000 | 32.132 | 2.049 | 30.083 | 302956 | 174.8 | 687.8 | 1098.5 | finished |

## Match time per episode

Split: catalog refresh (database fetch and change check, done on every call), TF-IDF window scoring, fuzzy phrase search, other (filtering, merge, boundary refinement).

| Patterns | Transcript | Transcript length (characters) | Total (s) | Catalog refresh (s) | TF-IDF scoring (s) | Fuzzy phrase (s) | Other (s) | Matches |
|---|---|---|---|---|---|---|---|---|
| 1000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.157 | 0.017 | 0.068 | 0.049 | 0.006 | 0 |
| 1000 | ep-andy-and-ari-e774e8022fab | 68780 | 0.362 | 0.019 | 0.135 | 0.177 | 0.009 | 3 |
| 1000 | ep-drink-champs-30c9a2d49f13 | 215448 | 0.993 | 0.022 | 0.442 | 0.525 | 0.085 | 23 |
| 10000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 0.633 | 0.236 | 0.051 | 0.271 | 0.047 | 0 |
| 10000 | ep-andy-and-ari-e774e8022fab | 68780 | 1.963 | 0.32 | 0.265 | 1.18 | 0.075 | 9 |
| 10000 | ep-drink-champs-30c9a2d49f13 | 215448 | 5.095 | 0.259 | 0.635 | 3.384 | 0.942 | 110 |
| 50000 | ep-ai-cloud-essentials-e8dc897fbd6b | 15997 | 4.919 | 1.816 | 1.224 | 1.589 | 0.267 | 0 |
| 50000 | ep-andy-and-ari-e774e8022fab | 68780 | 9.973 | 1.59 | 2.076 | 5.997 | 0.428 | 54 |
| 50000 | ep-drink-champs-30c9a2d49f13 | 215448 | 34.429 | 1.876 | 4.575 | 19.806 | 7.654 | 503 |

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
