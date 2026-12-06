"""Pattern audio fingerprints: store them from a retained original and carry them across a split or trim."""
import logging
import math

from rapidfuzz import fuzz

from audio_fingerprinter import AudioFingerprinter, FingerprintStoreResult
from storage import PathContainmentError, Storage
from text_pattern_matcher import split_template_text
from utils.markers import own_marker_span, usable_span
from utils.text import collapse_whitespace as _norm, extract_timed_spans_in_range

logger = logging.getLogger('podcast.pattern_audio')

RETAINED_MATCH_CANDIDATES = 20
# Minimum alignment score (0-100) for a template to count as found despite transcription differences
FUZZY_LOCATE_FLOOR = 88.0
# Shorter templates score too easily against unrelated text, so they must match exactly
FUZZY_LOCATE_MIN_CHARS = 40


def resolve_retained_original(db, storage, slug, episode_id, episode=None):
    """(path, None) for a retained original on disk, else (None, reason); episode is the row when already loaded."""
    episode = episode if episode is not None else db.get_episode(slug, episode_id)
    if not episode or not episode.get('original_file'):
        return None, 'original_not_retained'
    try:
        path = storage.get_original_path(slug, episode_id)
    except PathContainmentError:
        return None, 'original_not_retained'
    return (path, None) if path.exists() else (None, 'original_not_retained')


def candidate_spans(db, pattern_id, fingerprint, in_scope_only=False, recorded_first=False):
    """Newest retained matches and the fingerprint's recorded source as candidate spans, best first."""
    candidates = [
        {'podcast_slug': m['podcast_slug'], 'episode_id': m['episode_id'],
         'match_start': m['match_start'], 'match_end': m['match_end']}
        for m in db.get_retained_fingerprint_matches(pattern_id, RETAINED_MATCH_CANDIDATES, in_scope_only)]
    recorded = {
        'podcast_slug': fingerprint['source_podcast_slug'], 'episode_id': fingerprint['source_episode_id'],
        'match_start': fingerprint['source_start'], 'match_end': fingerprint['source_end']}
    return [recorded, *candidates] if recorded_first else [*candidates, recorded]


def first_retained_source(db, storage, candidates):
    """The first candidate span whose original is retained, as a source with its path, else None."""
    for cand in candidates:
        if not cand['podcast_slug'] or not cand['episode_id'] or \
                not usable_span(cand['match_start'], cand['match_end']):
            continue
        path, err = resolve_retained_original(db, storage, cand['podcast_slug'], cand['episode_id'])
        if err is None:
            return {'podcastSlug': cand['podcast_slug'], 'episodeId': cand['episode_id'],
                    'start': cand['match_start'], 'end': cand['match_end'], 'path': path}
    return None


class EpisodeAudio:
    """The retained original and the fingerprinter of one episode, each made on first use and shared by its patterns."""

    def __init__(self, db, slug, episode_id):
        self.db, self.slug, self.episode_id = db, slug, episode_id
        self._original = self._fingerprinter = None

    def original(self):
        if self._original is None:
            self._original = resolve_retained_original(self.db, Storage(), self.slug, self.episode_id)
        return self._original

    def fingerprinter(self):
        if self._fingerprinter is None:
            self._fingerprinter = AudioFingerprinter(db=self.db)
        return self._fingerprinter


def store_pattern_audio(db, slug, episode_id, pattern_id, start, end, *, force=False, episode_audio=None):
    """Fingerprint [start, end] of the retained original; force replaces a fingerprint and deleted audio."""
    episode_audio = episode_audio or EpisodeAudio(db, slug, episode_id)
    try:
        if not force and db.get_audio_fingerprint(pattern_id, with_blob=False) is not None:
            result = FingerprintStoreResult(False, 'fingerprint_exists')
        else:
            audio_path, err = episode_audio.original()
            if err:
                result = FingerprintStoreResult(False, 'original_not_retained')
            else:
                result = episode_audio.fingerprinter().store_fingerprint(
                    pattern_id, str(audio_path), start, end,
                    source_podcast_slug=slug, source_episode_id=episode_id, force=force)
    except Exception as e:
        logger.warning(f"Could not store audio for pattern {pattern_id}: {e}")
        result = FingerprintStoreResult(False, 'fingerprint_failed')
    if not result.stored:
        logger.debug(f"No fingerprint stored for pattern {pattern_id}: {result.skipped_reason}")
    return result


def _edge_time(spans, words, offsets, i, char_pos, fallback):
    """Time of char_pos inside segment i by linear interpolation, or fallback when it has no usable timing."""
    seg = spans[i]
    if seg['end'] <= seg['start'] or not words[i]:
        return fallback
    frac = min(max((char_pos - offsets[i]) / len(words[i]), 0.0), 1.0)
    return seg['start'] + frac * (seg['end'] - seg['start'])


def _find_text(joined, template, after, fuzzy):
    """(lo, hi) of template in joined at or after `after`: exact, else a strict fuzzy alignment when allowed."""
    lo = joined.find(template, after)
    if lo >= 0:
        return lo, lo + len(template)
    if not fuzzy or len(template) > len(joined) - after:
        return None
    alignment = fuzz.partial_ratio_alignment(template, joined[after:], score_cutoff=FUZZY_LOCATE_FLOOR)
    if alignment is None or alignment.dest_end <= alignment.dest_start:
        return None
    return after + alignment.dest_start, after + alignment.dest_end


def timed_words(db, slug, episode_id, start, end):
    """(spans, words, joined text, word offsets) of the transcript between start and end."""
    spans = extract_timed_spans_in_range(db.get_transcript_for_timestamps(slug, episode_id) or '', start, end)
    words = [_norm(span['text']) for span in spans]
    offsets = []
    offset = 0
    for word in words:
        offsets.append(offset)
        offset += len(word) + 1
    return spans, words, ' '.join(words), offsets


def _covered_segments(words, offsets, lo, hi):
    return [i for i, w in enumerate(words) if offsets[i] + len(w) > lo and offsets[i] < hi]


def own_pattern_spans(db, slug, episode_id, pattern_ids, start, end, text, *, locate=False, spans=None, timed=None):
    """Each pattern's own (start, end) inside the marked span, None where it cannot be derived; spans are placed ones.

    timed is timed_words over the same span, when the caller already has it.
    """
    if spans is not None:
        return {pid: spans.get(pid) for pid in pattern_ids}
    # locate: the templates were cut from the span by something other than split_template_text
    if not locate and (len(pattern_ids) < 2 or not text or len(split_template_text(text)) < 2):
        return {pid: (start, end) for pid in pattern_ids}
    unique = list(dict.fromkeys(pattern_ids))
    patterns = db.get_ad_patterns_by_ids(unique)
    templates = [(patterns.get(pid) or {}).get('text_template') for pid in unique]
    timed = timed or timed_words(db, slug, episode_id, start, end)
    return dict(zip(unique, own_template_spans(templates, start, end, timed, locate=locate), strict=True))


def own_template_spans(templates, start, end, timed, *, locate=False):
    """Each template's own (start, end) inside the marked span, in order; None where it cannot be derived.

    timed is timed_words over start-end.
    """
    spans, words, joined, offsets = timed
    found = {}
    after = 0
    for i, raw in enumerate(templates):
        template = _norm(raw)
        # split children come in text order, so a repeat inside an earlier child is not theirs
        fuzzy = locate and len(template) >= FUZZY_LOCATE_MIN_CHARS
        where = _find_text(joined, template, after if locate else 0, fuzzy) if template else None
        if where is None:
            continue
        lo, hi = where
        if locate:
            after = hi
        covered = _covered_segments(words, offsets, lo, hi)
        if covered:
            found[i] = (lo, hi, covered[0], covered[-1])
    own = [None] * len(templates)
    previous_last, previous_end = None, start
    for i, (lo, hi, first, last) in sorted(found.items(), key=lambda item: item[1][:2]):
        if lo <= 0 and hi >= len(joined):
            own[i] = (start, end)
        else:
            shared = previous_last == first
            # no usable timing on a shared segment: the first pattern keeps it whole, the next starts after it
            after = spans[first + 1]['start'] if first + 1 < len(spans) else spans[first]['end']
            begin_fallback = after if shared else spans[first]['start']
            begin = spans[first]['start'] if lo <= offsets[first] else _edge_time(
                spans, words, offsets, first, lo, begin_fallback)
            finish = spans[last]['end'] if hi >= offsets[last] + len(words[last]) else _edge_time(
                spans, words, offsets, last, hi, spans[last]['end'])
            begin, finish = max(start, begin), min(end, finish)
            own[i] = (begin, finish) if finish > begin else None
        if own[i] and own[i][0] < previous_end:
            # overlapping templates: the earlier pattern keeps the shared time
            own[i] = (previous_end, own[i][1]) if own[i][1] > previous_end else None
        if own[i]:
            previous_end = own[i][1]
        previous_last = last
    return own


def store_patterns_audio(db, slug, episode_id, pattern_ids, start, end, *, force_id=None, text=None, locate=False,
                         spans=None, timed=None):
    """Fingerprint each pattern over its own span, forcing only force_id; returns [(pattern_id, result)]."""
    # text is what the patterns were cut from; a pattern of a split text with no derivable range stores nothing.
    try:
        own = own_pattern_spans(db, slug, episode_id, pattern_ids, start, end, text, locate=locate, spans=spans,
                                timed=timed)
    except Exception as e:
        logger.warning(f"Could not derive the pattern spans of {slug}/{episode_id}: {e}")
        own = dict.fromkeys(pattern_ids)
    outcomes = []
    episode_audio = EpisodeAudio(db, slug, episode_id)
    for pid in pattern_ids:
        if own[pid] is None:
            outcomes.append((pid, FingerprintStoreResult(
                False, 'span_not_found' if locate else 'span_covers_multiple_patterns')))
        else:
            outcomes.append((pid, store_pattern_audio(
                db, slug, episode_id, pid, *own[pid], force=pid == force_id, episode_audio=episode_audio)))
    return outcomes


def _usable_fingerprint_row(conn, pattern_id, *, include_off=False):
    """The pattern's fingerprint row when it is on (or include_off) and its audio was not deleted, else None."""
    return conn.execute(
        "SELECT ap.id, af.source_podcast_slug, af.source_episode_id, af.source_start, af.source_end, "
        "ap.podcast_id, ap.created_from_episode_id, ap.text_template "
        "FROM audio_fingerprints af JOIN ad_patterns ap ON ap.id = af.pattern_id "
        "WHERE af.pattern_id = ? AND (af.enabled = 1 OR ?) AND ap.audio_removed = 0",
        (pattern_id, int(include_off))).fetchone()


def locate_template_span(db, slug, episode_id, template, timed=None):
    """The whole-segment (start, end) of template verbatim in an episode's transcript, else None; timed is a parsed transcript."""
    template = _norm(template)
    if not template:
        return None
    spans, words, joined, offsets = timed or timed_words(db, slug, episode_id, 0, math.inf)
    where = _find_text(joined, template, 0, False)
    covered = _covered_segments(words, offsets, *where) if where else []
    if not covered:
        return None
    span = (spans[covered[0]]['start'], spans[covered[-1]]['end'])
    return span if usable_span(*span) else None


def _creating_episode(db, storage, pattern):
    """The pattern's creating episode with its retained original, else None."""
    if not pattern:
        return None
    slug, episode_id = pattern['podcast_id'], pattern['created_from_episode_id']
    if not slug or not episode_id:
        return None
    episode = db.get_episode(slug, episode_id)
    path, err = resolve_retained_original(db, storage, slug, episode_id, episode)
    return None if err else {'slug': slug, 'episode_id': episode_id, 'episode': episode, 'path': path}


def _creating_source(created, span):
    if span is None:
        return None
    return {'podcastSlug': created['slug'], 'episodeId': created['episode_id'],
            'start': span[0], 'end': span[1], 'path': created['path'], 'derived': True}


def _located_source(db, created, text):
    if 'timed' not in created:
        created['timed'] = timed_words(db, created['slug'], created['episode_id'], 0, math.inf)
    return _creating_source(created, locate_template_span(
        db, created['slug'], created['episode_id'], text, timed=created['timed']))


def creating_episode_source(db, storage, pattern, *, created=None, skip_locate=False):
    """Source in the pattern's creating episode: where its text is, else its own marker; created/skip_locate reuse earlier work."""
    created = created or _creating_episode(db, storage, pattern)
    if created is None:
        return None
    found = None if skip_locate else _located_source(db, created, pattern['text_template'])
    return found or _creating_source(created, own_marker_span(created['episode'], pattern['id']))


def _same_text(a, b):
    return _norm(a) == _norm(b)


def rebuild_audio_source(db, conn, pattern_id, *, prefer_text=None):
    """(source, wanted): the recorded source if retained, else an in-scope match, else the creating episode.

    prefer_text is the pre-edit template of a trim or split; its wording came from the creating episode, so that leads.
    """
    row = _usable_fingerprint_row(conn, pattern_id)
    if row is None:
        return None, False
    storage = Storage()
    created = _creating_episode(db, storage, row) if prefer_text else None
    found = _located_source(db, created, prefer_text) if created else None
    if found is None:
        found = first_retained_source(
            db, storage, candidate_spans(db, pattern_id, row, in_scope_only=True, recorded_first=True))
    if found is None and not (prefer_text and created is None):
        found = creating_episode_source(
            db, storage, row, created=created,
            skip_locate=bool(prefer_text) and _same_text(prefer_text, row['text_template']))
    if found is None:
        return None, True
    return {'slug': found['podcastSlug'], 'episode_id': found['episodeId'],
            'start': found['start'], 'end': found['end']}, True


def unresolved_audio_outcomes(pattern_id):
    """The outcome reported for a pattern whose audio is on but has no retained source to rebuild from."""
    return [(pattern_id, FingerprintStoreResult(False, 'original_not_retained'))]


def turned_off_audio_outcomes(pattern_id):
    """The outcome for a trim with no retained source that switched the old fingerprint off."""
    return [(pattern_id, FingerprintStoreResult(False, 'audio_turned_off'))]


def carry_audio_to_children(db, source, child_ids, *, spans=None):
    """Fingerprint each still-active split child over its own span of the parent's source; best effort."""
    if not source:
        return []
    try:
        active = [pid for pid, p in db.get_ad_patterns_by_ids(child_ids).items() if p.get('is_active')]
        child_ids = [pid for pid in child_ids if pid in active]
        if not child_ids:
            return []
        return store_patterns_audio(
            db, source['slug'], source['episode_id'], child_ids, source['start'], source['end'], locate=True,
            spans=spans)
    except Exception as e:
        logger.warning(f"Could not carry audio to split patterns {child_ids}: {e}")
        return []


def rebuild_pattern_audio(db, source, pattern_id, expected_text, *, locate=True, spans=None, include_off=False):
    """Force-replace a pattern's fingerprint from source while its text is still expected_text; include_off allows a switched-off one."""
    if not source:
        return []
    try:
        pattern = db.get_ad_pattern_by_id(pattern_id)
        if (not pattern or pattern.get('text_template') != expected_text
                or _usable_fingerprint_row(db.get_connection(), pattern_id, include_off=include_off) is None):
            return []
        if locate:
            return store_patterns_audio(
                db, source['slug'], source['episode_id'], [pattern_id], source['start'], source['end'],
                force_id=pattern_id, locate=True, spans=spans)
        return [(pattern_id, store_pattern_audio(
            db, source['slug'], source['episode_id'], pattern_id, source['start'], source['end'], force=True))]
    except Exception as e:
        logger.warning(f"Could not rebuild audio for pattern {pattern_id}: {e}")
        return []
