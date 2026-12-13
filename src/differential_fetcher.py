"""Cross-fetch differential fetcher (Layer 3).

Re-fetches an episode enclosure with a different podcast-client User-Agent after transcription and diffs the
two files. Audio that differs across fetches is dynamically inserted by definition; identical audio is content
or a baked-in ad.

The primary download uses the configured download UA (see transcriber.download_audio); the refetch always
presents a different, realistic podcast-client string, since ad decisioning keys on the request fingerprint
and UA plus natural time spacing is the only variation available.
"""

import logging
import os
import random
from collections.abc import Callable

import numpy as np

from audio_analysis.silence_detector import SilenceDetector
from config import HTTP_MAX_REDIRECTS_FEED
from utils.audio import get_audio_duration
from user_agent import download_user_agent
from utils.http import redact_exc, safe_url_for_log
from utils.markers import DAI_PROBE_LEAD_S, DAI_PROBE_REF_S, dai_probe_window, merge_runs
from utils.safe_http import URLTrust, safe_get, stream_to_file_capped
from utils.subprocess_registry import tracked_run
from utils.ffmpeg_run import SAFE_MEDIA_INPUT_ARGS

# Realistic podcast-client UA strings for the refetch pool.
REFETCH_USER_AGENTS = (
    # Apple Podcasts on iOS
    'Podcasts/1650.1 CFNetwork/1494.0.7 Darwin/23.4.0',
    # Overcast
    'Overcast/3.0 (+http://overcast.fm/; iOS podcast app)',
    # Pocket Casts
    'PocketCasts/7.61 (+https://pocketcasts.com/)',
    # AntennaPod
    'AntennaPod/3.4.0',
    # Castro
    'Castro/2024.11 (iPhone; iOS 17.5)',
)

# DAI hosting / analytics-prefix domains. Prefix services chain the
# downstream hosts inside the URL path (e.g. pdst.fm/e/chrt.fm/track/...),
# so substring-matching one enclosure URL covers the whole redirect chain.
DAI_URL_DOMAINS = (
    'pdst.fm',
    'pscrb.fm',
    'mgln.ai',
    'megaphone.fm',
    'podtrac.com',
    'chrt.fm',
    'arttrk.com',
    'clrtpod.com',
    'dts.podtrac.com',
)


def pick_refetch_user_agent(first_ua: str | None, fallback_ua: str | None = None) -> str:
    """Pick a client different from the primary and any accepted fallback."""
    pool = [ua for ua in REFETCH_USER_AGENTS if ua not in (first_ua, fallback_ua)]
    return random.choice(pool)


def is_likely_dai_feed(enclosure_urls) -> bool:
    """True when any enclosure URL matches a known DAI/prefix domain."""
    for url in enclosure_urls or []:
        lowered = (url or '').lower()
        if any(domain in lowered for domain in DAI_URL_DOMAINS):
            return True
    return False


# --- Alignment engine -------------------------------------------------------

# 8kHz mono PCM is the shared analysis timebase for alignment.
PCM_RATE = 8000
# silencedetect fingerprint parameters (spec Layer 3.2: -35 dB / 0.2 s).
SILENCE_NOISE_DB = -35.0
SILENCE_MIN_S = 0.2
# Keep only the longest silences on very chatty files so the DP stays small.
MAX_SILENCE_MARKS = 400
# Also keep the longest silence per stretch of the file, so long files keep a landmark everywhere.
SILENCE_STRETCH_S = 30.0
# Interval tolerance for duration-matched chaining.
CHAIN_TOLERANCE_S = 0.5
# Normalized cross-correlation: reference length and search radius.
XCORR_REF_S = DAI_PROBE_REF_S
XCORR_SEARCH_S = 2.0
# Minimum peak correlation to call a block identical across fetches.
XCORR_MIN_CORR = 0.75
# Differential regions shorter than this are alignment noise, not fills.
MIN_REGION_S = 1.0
# Whole-file re-encode guard (#541): a CDN re-encode on the refetch stops identical content from correlating,
# so nearly the whole run falls to the differential complement. Discard only when both >70% reads as
# differing (a real show is almost never >70% ads) and identical coverage is <15% (the aligner never locked on);
# requiring both keeps a genuinely ad-heavy but correctly-aligned episode's discrete ads.
DIFFERENTIAL_MAX_FRACTION = 0.7
IDENTICAL_MIN_FRACTION = 0.15
# ffmpeg decode guard.
DECODE_TIMEOUT_S = 600

logger = logging.getLogger('podcast.differential_fetcher')


def _decode_pcm(audio_path: str, work_dir: str, tag: str) -> np.ndarray:
    """Decode audio to 8kHz mono float32 in [-1, 1]."""
    pcm_path = os.path.join(work_dir, f'diff_{tag}.pcm')
    try:
        tracked_run(
            ['ffmpeg', *SAFE_MEDIA_INPUT_ARGS, '-y', '-i', audio_path, '-ac', '1', '-ar', str(PCM_RATE),
             '-f', 's16le', '-acodec', 'pcm_s16le', pcm_path],
            check=True, capture_output=True, timeout=DECODE_TIMEOUT_S)
        data = np.fromfile(pcm_path, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        logger.error('PCM decode/read failed for %s (tag=%s)', audio_path, tag)
        raise
    finally:
        if os.path.exists(pcm_path):
            os.unlink(pcm_path)
    return data


def _silence_marks(audio_path: str, duration_s: float) -> list:
    """Silence-midpoint fingerprints bracketed by virtual file-edge marks."""
    spans = SilenceDetector(
        noise_db=SILENCE_NOISE_DB, min_silence_s=SILENCE_MIN_S).detect(audio_path)
    if len(spans) > MAX_SILENCE_MARKS:
        kept = sorted(spans, key=lambda s: s['duration'],
                      reverse=True)[:MAX_SILENCE_MARKS]
        longest = {}
        for s in spans:
            stretch = int((s['start'] + s['end']) / 2.0 // SILENCE_STRETCH_S)
            if stretch not in longest or s['duration'] > longest[stretch]['duration']:
                longest[stretch] = s
        unique = {id(s): s for s in (*kept, *longest.values())}
        spans = sorted(unique.values(), key=lambda s: s['start'])
    marks = [(s['start'] + s['end']) / 2.0 for s in spans]
    return [0.0] + marks + [duration_s]


def _chain_marks(run_marks: list, ref_marks: list) -> list:
    """Duration-matched chaining: LCS-style DP over inter-mark intervals.

    Returns matched (i, j) pairs: run block [run_marks[i], run_marks[i+1]] aligns with refetch block
    [ref_marks[j], ref_marks[j+1]].
    """
    run_iv = [run_marks[i + 1] - run_marks[i] for i in range(len(run_marks) - 1)]
    ref_iv = [ref_marks[j + 1] - ref_marks[j] for j in range(len(ref_marks) - 1)]
    n, m = len(run_iv), len(ref_iv)
    dp = np.zeros((n + 1, m + 1), dtype=np.int32)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            if abs(run_iv[i - 1] - ref_iv[j - 1]) <= CHAIN_TOLERANCE_S:
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])
    pairs = []
    i, j = n, m
    while i > 0 and j > 0:
        if (abs(run_iv[i - 1] - ref_iv[j - 1]) <= CHAIN_TOLERANCE_S
                and dp[i][j] == dp[i - 1][j - 1] + 1):
            pairs.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif dp[i - 1][j] >= dp[i][j - 1]:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def _prepare_template(run_pcm: np.ndarray, run_t: float, ref_s: float):
    """Mean-removed run reference at run_t with its norm; None when short or silent."""
    ref_len = int(ref_s * PCM_RATE)
    a0 = int(run_t * PCM_RATE)
    template = run_pcm[a0:a0 + ref_len].astype(np.float64)
    if len(template) < ref_len:
        return None
    template = template - template.mean()
    t_norm = np.sqrt(np.sum(template ** 2))
    if t_norm < 1e-9:
        return None
    # Template spectra keyed by FFT size, filled on first use.
    return {'template': template, 'norm': t_norm, 'spectra': {}}


def _block_correlation(run_pcm: np.ndarray, ref_pcm: np.ndarray, run_t: float,
                       coarse_offset: float, *, ref_s: float = XCORR_REF_S,
                       search_s: float = XCORR_SEARCH_S, prepared=None):
    """Peak normalized cross-correlation of one run block against the refetch.

    Correlates a ref_s reference from the run file at run_t against the refetch within +-search_s of the
    coarse silence-chain offset (FFT-based, so a 4s reference over an 8s search span stays cheap). Returns the
    peak NCC in [-1, 1], or None when a window falls outside either file or the reference is silent.
    `prepared` is the block's _prepare_template result, so several offsets share one template.

    Only the correlation confidence is consumed: the coarse silence-midpoint boundaries already meet the 0.5s
    region tolerance and the +-3s downstream corroboration, so the sub-sample peak lag is not returned.
    """
    if prepared is None:
        prepared = _prepare_template(run_pcm, run_t, ref_s)
    if prepared is None:
        return None
    template, t_norm = prepared['template'], prepared['norm']
    ref_len = len(template)
    b0 = max(0, int((run_t + coarse_offset - search_s) * PCM_RATE))
    b1 = int((run_t + coarse_offset + search_s) * PCM_RATE) + ref_len
    # A window ending before the refetch starts would wrap the slice to most of the file.
    if b1 - b0 < ref_len:
        return None
    haystack = ref_pcm[b0:b1].astype(np.float64)
    if len(haystack) < ref_len:
        return None
    haystack = haystack - haystack.mean()

    n_lags = len(haystack) - ref_len + 1
    nfft = 1
    while nfft < len(haystack) + ref_len:
        nfft <<= 1
    spectrum = prepared['spectra'].get(nfft)
    if spectrum is None:
        spectrum = prepared['spectra'][nfft] = np.conj(np.fft.rfft(template, nfft))
    corr = np.fft.irfft(np.fft.rfft(haystack, nfft) * spectrum, nfft)[:n_lags]
    # Sliding L2 norm of every haystack window. The haystack mean is removed
    # once globally rather than per-window: an approximation that holds for
    # AC-coupled audio and keeps normalization O(n).
    sq = np.concatenate(([0.0], np.cumsum(haystack ** 2)))
    win_norm = np.sqrt(np.maximum(sq[ref_len:] - sq[:-ref_len], 1e-12))
    ncc = corr / (t_norm * win_norm)
    return float(np.max(ncc))


def _tail_matches(run_pcm: np.ndarray, ref_pcm: np.ndarray, end: float,
                  head_end: float, offset: float) -> bool:
    """True unless the block tail fails to match at the head's offset (material dropped mid-block).

    A head probe cannot see material dropped after the head; a block too short for a tail window passes."""
    tail_t = end - DAI_PROBE_LEAD_S - XCORR_REF_S
    if tail_t < head_end:
        return True
    prepared = _prepare_template(run_pcm, tail_t, XCORR_REF_S)
    if prepared is None:
        return True
    # No window means the refetch ends before this tail: that material is missing, not unmeasurable.
    corr = _block_correlation(run_pcm, ref_pcm, tail_t, offset, ref_s=XCORR_REF_S,
                              search_s=XCORR_SEARCH_S * 2, prepared=prepared)
    return corr is not None and corr >= XCORR_MIN_CORR


def _probe_block(run_pcm: np.ndarray, ref_pcm: np.ndarray, start: float,
                 end: float, offsets: list, *, allow_retry: bool = False):
    """Measure one silence-delimited run block against the refetch.

    Returns (kind, corr): ('identical'|'differential', float) for a usable probe, ('unknown', None) when the
    block is too short or the probe window is unusable (silent template, window outside either file).

    Each candidate offset is probed and the best corr kept. With allow_retry (unmatched blocks probed at
    inherited neighbor offsets), a best score below XCORR_MIN_CORR gets one retry at the best offset with a
    doubled search window (drift re-probe): an inherited offset stale by more than XCORR_SEARCH_S (e.g.
    silencedetect missed a mark on the refetch) would otherwise mislabel identical audio as differential.
    Chain-matched blocks are probed without retry at their own offset; the caller re-probes a low score
    there at the neighbouring offsets with allow_retry. Every identical head also needs a matching tail.
    """
    block_len = end - start
    if block_len < MIN_REGION_S:
        return 'unknown', None
    # Lead past the half-silence at the block edge when there is room.
    run_t, probe_end = dai_probe_window(start, end)
    ref_s = round(probe_end - run_t, 6)  # float noise must not drop a template sample
    prepared = _prepare_template(run_pcm, run_t, ref_s)
    corr, best_offset = None, None
    for offset in offsets:
        c = _block_correlation(run_pcm, ref_pcm, run_t, offset, ref_s=ref_s,
                               prepared=prepared)
        if c is not None and (corr is None or c > corr):
            corr, best_offset = c, offset
    if corr is None:
        return 'unknown', None
    if corr < XCORR_MIN_CORR and allow_retry:
        retry = _block_correlation(run_pcm, ref_pcm, run_t, best_offset, ref_s=ref_s,
                                   search_s=XCORR_SEARCH_S * 2, prepared=prepared)
        if retry is not None and retry > corr:
            corr = retry
    if len(offsets) > 1 and logger.isEnabledFor(logging.DEBUG):
        logger.debug('Unmatched block %.1f-%.1fs: best offset %+.2fs of %s, '
                     'corr %.3f', start, end, best_offset,
                     [round(o, 2) for o in offsets], corr)
    if corr >= XCORR_MIN_CORR and not _tail_matches(
            run_pcm, ref_pcm, end, run_t + ref_s, best_offset):
        return 'unknown', None
    kind = 'identical' if corr >= XCORR_MIN_CORR else 'differential'
    return kind, corr


def _distinct_offsets(candidates, tried=()) -> list:
    """Set candidates more than XCORR_SEARCH_S from `tried` and from each other: nearer ones share a search window."""
    seen, distinct = list(tried), []
    for c in candidates:
        if c is not None and all(abs(c - k) > XCORR_SEARCH_S for k in seen):
            seen.append(c)
            distinct.append(c)
    return distinct


def _anchor_offset(anchor_pairs: list, t: float) -> float:
    """Coarse offset at run time ``t`` interpolated from cue anchor pairs.

    Each anchor is (primary_time, refetch_time) for the same template cue; its delta (refetch - primary) is the
    true offset at that instant. Deltas are linearly interpolated between anchors and clamp to the nearest
    anchor's delta outside the range (a single anchor is a constant offset). Caller guarantees a non-empty list.
    """
    anchors = sorted(anchor_pairs)
    if t <= anchors[0][0]:
        return anchors[0][1] - anchors[0][0]
    if t >= anchors[-1][0]:
        return anchors[-1][1] - anchors[-1][0]
    # Pairwise adjacent-anchor walk: anchors[1:] is always one shorter.
    for (p0, r0), (p1, r1) in zip(anchors, anchors[1:], strict=False):
        if p0 <= t <= p1:
            d0, d1 = r0 - p0, r1 - p1
            if p1 - p0 <= 0:
                return d1
            return d0 + (t - p0) / (p1 - p0) * (d1 - d0)
    return anchors[-1][1] - anchors[-1][0]


def _align_and_diff_pcm(run_pcm: np.ndarray, ref_pcm: np.ndarray,
                        run_marks: list, ref_marks: list,
                        anchor_pairs: list | None = None) -> dict:
    """Diff two decoded fetches given their silence marks (see align_and_diff).

    Probes every silence-delimited run block, so every emitted region carries a measured corr: 'identical' and
    'differential' from the peak NCC of the block's own probe, 'unknown' (corr None) when it could not be
    measured. Unmatched blocks (no duration-matched refetch counterpart, typically DAI fills of differing
    length) are probed at the cue-anchored offset (when ``anchor_pairs`` is given) and at both neighbouring
    matched blocks' offsets, keeping the best corr: an ad inserted only in the refetch steps the offset between
    neighbours. Chain-matched blocks use their own offset; one that probes differential is re-probed at the
    previous, next and cue-anchored offsets, and a pairing so disproven is replaced in `offsets`.
    """
    pairs = _chain_marks(run_marks, ref_marks)
    offsets = {i: ref_marks[j] - run_marks[i] for i, j in pairs}
    n_blocks = len(run_marks) - 1

    # Duration alone can pair a content block with an unrelated one, so a differential chained block is
    # re-probed at its neighbours' offsets, before next_offset is built from the corrected pairings.
    matched_idx = sorted(offsets)
    matched_result = {}
    for pos, i in enumerate(matched_idx):
        start, end = run_marks[i], run_marks[i + 1]
        kind, corr = _probe_block(run_pcm, ref_pcm, start, end, [offsets[i]])
        if kind == 'differential':
            alts = (offsets[matched_idx[pos - 1]] if pos > 0 else None,
                    offsets[matched_idx[pos + 1]] if pos + 1 < len(matched_idx) else None,
                    _anchor_offset(anchor_pairs, start) if anchor_pairs else None)
            for alt in _distinct_offsets(alts, tried=[offsets[i]]):
                # Only a head and tail match replaces the pairing; allow_retry adds the drift retry.
                alt_kind, alt_corr = _probe_block(run_pcm, ref_pcm, start, end, [alt], allow_retry=True)
                if alt_kind == 'identical':
                    offsets[i], kind, corr = alt, alt_kind, alt_corr
                    break
        matched_result[i] = (kind, corr)

    next_offset = [None] * n_blocks
    upcoming = None
    for i in range(n_blocks - 1, -1, -1):
        if i in offsets:
            upcoming = offsets[i]
        next_offset[i] = upcoming

    # Both fetches usually share their first and last sample, so unmatched blocks before the first and after
    # the last chain match also try the file-start and file-end alignments (every block when nothing chains).
    first_matched = matched_idx[0] if matched_idx else n_blocks
    last_matched = matched_idx[-1] if matched_idx else -1
    end_offset = (len(ref_pcm) - len(run_pcm)) / PCM_RATE
    blocks = []
    last_offset = None
    for i in range(n_blocks):
        start, end = run_marks[i], run_marks[i + 1]
        if i in offsets:
            last_offset = offsets[i]
            kind, corr = matched_result[i]
        else:
            anchor = _anchor_offset(anchor_pairs, start) if anchor_pairs else None
            edge = (0.0 if i < first_matched else None, end_offset if i > last_matched else None)
            candidates = _distinct_offsets((anchor, last_offset, next_offset[i], *edge))
            if not candidates:
                kind, corr = 'unknown', None
            else:
                kind, corr = _probe_block(run_pcm, ref_pcm, start, end, candidates,
                                          allow_retry=True)
        blocks.append({'start_s': start, 'end_s': end,
                       'kind': kind, 'corr': corr})

    # Blocks tile the run file. Adjacent 'identical' (and 'unknown') blocks merge into one region; merged
    # identical corr is the min (the weakest member still cleared XCORR_MIN_CORR). Differential blocks are
    # emitted per block, each with its own measured corr: aggregating corr across a multi-block break would let
    # one borderline member veto the whole break at the downstream corr gate. Qualifying candidates are merged
    # after gating in ad_detector.dai_differential_ads.
    merged = []
    for block in blocks:
        if (merged and block['kind'] != 'differential'
                and merged[-1]['kind'] == block['kind']):
            prev = merged[-1]
            prev['end_s'] = block['end_s']
            if block['corr'] is not None:
                prev['corr'] = min(prev['corr'], block['corr'])
        else:
            merged.append(dict(block))
    regions = [{'start_s': round(r['start_s'], 2),
                'end_s': round(r['end_s'], 2),
                'kind': r['kind'],
                'corr': None if r['corr'] is None else round(r['corr'], 3)}
               for r in merged]

    # Re-encode guard (#541): see the constants above for the rationale. Fractions are computed over the
    # measured duration (identical + differential): 'unknown' regions are unmeasured, so counting them in the
    # denominator would dilute the differential fraction and let a whole-file re-encode slip past on a chatty file.
    differential_dur = sum(r['end_s'] - r['start_s']
                           for r in regions if r['kind'] == 'differential')
    identical_dur = sum(r['end_s'] - r['start_s']
                        for r in regions if r['kind'] == 'identical')
    measured_dur = differential_dur + identical_dur
    if measured_dur > 0:
        differential_fraction = differential_dur / measured_dur
        identical_fraction = identical_dur / measured_dur
        if (differential_fraction > DIFFERENTIAL_MAX_FRACTION
                and identical_fraction < IDENTICAL_MIN_FRACTION):
            logger.warning(
                'Differential alignment unreliable: differential_fraction'
                '=%.2f (max %.2f), identical_fraction=%.2f (min %.2f) over '
                '%.0fs measured; discarding regions as likely whole-file '
                're-encode',
                differential_fraction, DIFFERENTIAL_MAX_FRACTION,
                identical_fraction, IDENTICAL_MIN_FRACTION, measured_dur)
            return {'status': 'unreliable_reencode', 'regions': []}

    has_diff = any(r['kind'] == 'differential' for r in regions)
    return {'status': 'ok' if has_diff else 'no_differential',
            'regions': regions}


def align_and_diff(run_file: str, refetch_file: str, work_dir: str,
                   anchor_pairs: list | None = None) -> dict:
    """Align two fetches of one episode and diff them.

    Pure over file paths (ffmpeg + numpy, no network). Returns {'status': 'ok' | 'no_differential' |
    'unreliable_reencode', 'regions': [...]} with regions in run-file coordinates. kind 'identical' means the
    audio matches across fetches (content or baked-in ad); 'differential' means it differs (dynamically
    inserted); 'unknown' means the block could not be measured (corr None) and is never a candidate.
    no_differential means "no differential found", not "no DAI": same-fill re-rolls are a known false negative.
    unreliable_reencode means alignment failed wholesale (e.g. the CDN re-encoded the whole file on refetch);
    regions is empty so downstream treats it as no differential (#541).

    anchor_pairs (2.76.0): (primary_time, refetch_time) template-cue anchor pairs; the probe offset for
    chain-unmatched blocks is interpolated between anchors instead of inherited. Empty/None keeps prior behavior.
    """
    run_pcm = _decode_pcm(run_file, work_dir, 'run')
    ref_pcm = _decode_pcm(refetch_file, work_dir, 'refetch')

    run_marks = _silence_marks(run_file, len(run_pcm) / PCM_RATE)
    ref_marks = _silence_marks(refetch_file, len(ref_pcm) / PCM_RATE)
    result = _align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks,
                                 anchor_pairs=anchor_pairs)
    if result['status'] == 'unreliable_reencode':
        logger.warning('Discarded differential regions for %s',
                       os.path.basename(run_file))
    return result


# --- Refetch ---------------------------------------------------------------

# Refetch may not exceed this multiple of the primary file's size.
REFETCH_SIZE_FACTOR = 1.5
# Total refetch time budget: the refetch is optional evidence, a slow host must not hold the pipeline.
REFETCH_MAX_SECONDS = 300


def match_cue_anchor_pairs(primary_cues: list, refetch_cues: list) -> list:
    """Greedy in-order pairing of same-template cues across the two fetches.

    Inputs are [{'time': float, 'template_id': ...}]. Each primary cue (in time order) pairs with the first unused
    refetch cue of the same template_id whose time keeps the refetch sequence monotonic, so DAI length changes
    between breaks cannot cross-pair cues. Returns [(primary_time, refetch_time), ...].
    """
    pairs = []
    remaining = sorted(refetch_cues, key=lambda c: c['time'])
    used = [False] * len(remaining)
    last_refetch_t = float('-inf')
    for cue in sorted(primary_cues, key=lambda c: c['time']):
        for j, ref_cue in enumerate(remaining):
            if used[j] or ref_cue['template_id'] != cue['template_id']:
                continue
            if ref_cue['time'] <= last_refetch_t:
                continue
            pairs.append((float(cue['time']), float(ref_cue['time'])))
            used[j] = True
            last_refetch_t = ref_cue['time']
            break
    return pairs


def fetch_and_diff(enclosure_url: str, run_file_path: str, work_dir: str,
                   timeout_s: int = 300, cue_scan=None,
                   primary_cues: Callable[[], list] | None = None,
                   primary_user_agent: str | None = None,
                   fallback_user_agent: str | None = None) -> dict:
    """Refetch the enclosure with a rotated podcast-client UA and diff it against the run file.

    Never raises: every failure returns status 'error' so the pipeline can record it and continue. timeout_s is
    the per-read timeout passed to safe_get; the whole download is bounded by REFETCH_MAX_SECONDS.

    Cue fusion (2.76.0): ``cue_scan`` is an optional callable (refetch_path) -> [{'time', 'template_id'}] run after
    the download and before alignment, so the refetch's template cues persist in the result ('refetch_cues') and
    anchor the probe offsets of the same pass (paired against ``primary_cues``, a zero-arg callable resolved only
    here, after the refetch scan, so the caller can still be computing them meanwhile). A failure on either side
    logs once and degrades to no cues; it never fails the differential. The refetch file is deleted here in all cases.
    """
    # Checked before the never-raises boundary below: a non-callable here is a
    # caller bug, and swallowing it would silently drop every cue anchor.
    if primary_cues is not None and not callable(primary_cues):
        raise TypeError('primary_cues must be a zero-argument callable')
    ua = pick_refetch_user_agent(primary_user_agent or download_user_agent(), fallback_user_agent)
    meta = {'ua': ua, 'size': None, 'duration': None}
    refetch_path = os.path.join(work_dir, 'refetch_audio')
    try:
        run_size = os.path.getsize(run_file_path)
        max_bytes = int(run_size * REFETCH_SIZE_FACTOR)
        response = safe_get(
            enclosure_url,
            trust=URLTrust.FEED_CONTENT,
            timeout=(10, timeout_s),
            max_redirects=HTTP_MAX_REDIRECTS_FEED,
            stream=True,
            headers={'User-Agent': ua, 'Accept': '*/*'},
        )
        try:
            response.raise_for_status()
            with open(refetch_path, 'wb') as fh:
                stream_to_file_capped(response, fh, max_bytes, max_seconds=REFETCH_MAX_SECONDS)
        finally:
            response.close()
        meta['size'] = os.path.getsize(refetch_path)
        meta['duration'] = get_audio_duration(refetch_path)
        refetch_cues = None
        anchor_pairs = None
        if cue_scan is not None:
            try:
                refetch_cues = list(cue_scan(refetch_path))
                # Resolved after the scan, so the wait for the primary cues
                # overlaps it instead of serializing in front of it.
                primary = primary_cues() if primary_cues is not None else []
                anchor_pairs = match_cue_anchor_pairs(primary or [], refetch_cues)
            except Exception as e:
                # A scan hook raising, malformed cue dicts, or the primary-cue
                # wait timing out: each degrades to no anchors rather than
                # failing the whole differential.
                logger.warning('Cue anchoring skipped (non-fatal): %s', e)
                refetch_cues = []
                anchor_pairs = []
        aligned = align_and_diff(run_file_path, refetch_path, work_dir,
                                 anchor_pairs=anchor_pairs)
        result = {'status': aligned['status'], 'regions': aligned['regions'],
                  'refetch_meta': meta, 'error': None}
        if refetch_cues is not None:
            result['refetch_cues'] = refetch_cues
        return result
    except Exception as e:
        # Never-raises boundary: any failure (network, decode, numpy internals)
        # degrades to 'error' so the pipeline records it and continues.
        logger.warning(
            f"Differential refetch failed for "
            f"{safe_url_for_log(enclosure_url)}: {e}")
        return {'status': 'error', 'regions': [], 'refetch_meta': meta,
                'error': redact_exc(e)}
    finally:
        try:
            if os.path.exists(refetch_path):
                os.unlink(refetch_path)
        except OSError:
            pass


def differential_region_overlapping(dai_differential, start: float, end: float,
                                    corr_max: float):
    """The measured `differential` region overlapping [start, end), or None.

    A high-corr region mostly matched across fetches and proves nothing, so corr must be numeric and at or under
    corr_max; legacy stored regions carry a hard-coded 0.0 and still qualify. Shared by the validator's Layer 3
    corroboration and the keep-map override so the two cannot drift. Overlap is strict, not
    utils.time.ranges_overlap: a marker merely touching a region's edge shares no audio and is not evidence.
    """
    regions = (dai_differential or {}).get('regions') or []
    for region in regions:
        if region.get('kind') != 'differential':
            continue
        corr = region.get('corr')
        if not isinstance(corr, (int, float)) or isinstance(corr, bool):
            continue
        if corr > corr_max:
            continue
        try:
            if float(region['start_s']) < float(end) and float(region['end_s']) > float(start):
                return region
        except (KeyError, TypeError, ValueError):
            continue
    return None


def identical_coverage(dai_differential, start: float, end: float) -> float:
    """Fraction of [start, end) in measured identical regions; 0.0 if a differential one overlaps."""
    regions = (dai_differential or {}).get('regions') or []
    span = float(end) - float(start)
    if span <= 0:
        return 0.0
    covered = []
    for region in regions:
        try:
            lo, hi = max(float(region['start_s']), start), min(float(region['end_s']), end)
        except (KeyError, TypeError, ValueError):
            continue
        if hi <= lo:
            continue
        if region.get('kind') == 'differential':
            return 0.0
        corr = region.get('corr')
        if (region.get('kind') == 'identical' and isinstance(corr, (int, float))
                and not isinstance(corr, bool) and corr >= XCORR_MIN_CORR):
            covered.append((lo, hi))
    # Overlapping regions from a hand-built or legacy payload must not count twice.
    return sum(hi - lo for lo, hi in merge_runs(covered)) / span
