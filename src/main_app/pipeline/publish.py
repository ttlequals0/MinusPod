"""Chapter remapping, chapter publishing and asset generation."""

import logging
import threading
from contextlib import contextmanager
from ad_chapters import (
    ID3_CHAPTER_SOURCE_KEY,
    merge_ad_chapters, public_chapters, refresh_keep_like_markers,
    resolve_ad_chapter_config, strip_ad_chapters,
)

from audio_processor import get_replacement_duration
from cancel import STOP_EXCEPTIONS

from utils.audio import get_audio_duration
from utils.time import (
    adjust_timestamp, merge_cut_spans, span_inside_any_cut,
)

from description_chapters import TO_END, chapter_trim_spans
from config import (
    CHAPTER_TRIM_SOURCES, DESCRIPTION_CHAPTER_STAGE,
    CHAPTERS_MODE_AUTO,
    CHAPTERS_MODE_OFF,
    MIN_PRESERVED_CHAPTERS,
    is_pending_review, is_keep_like, normalize_segment_category,
    resolve_chapters_mode, resolve_show_notes_chapters,
)

from embedded_chapters import embed_chapters, probe_chapters, MIN_CHAPTER_SECONDS
from id3_chapters import ChapterTagError
from upstream_chapters import chapters_document, fetch_upstream_chapters
from llm_capabilities import (
    PASS_CHAPTER_GENERATION, clear_fallback,
)

from llm_client import (
    ProviderAccountChangedError, ProviderRateLimitedError, llm_disabled,
)

from rate_limit_hold import (
    hold_message,
    hold_queue_for_provider_limit,
)

from user_agent import feed_user_agent, settled_download_user_agent
from utils.constants import EpisodeStatus
from utils.language import get_pattern_language

from main_app.pipeline import common
from main_app.pipeline.shared import (db, storage)

audio_logger = logging.getLogger('podcast.audio')


def _unadjust_timestamp(processed_time, cuts, replacement_duration=0.0):
    """Inverse of utils.time.adjust_timestamp: map a processed-timeline time to the original.

    Values are seconds; cuts are in original-episode coordinates. A timestamp
    inside a replacement beep has no original content and maps to the cut's
    start. A span's own 'replacement_duration' (utils.time.merge_cut_spans) wins
    over the `replacement_duration` argument, the fallback for legacy persisted
    cuts without it."""
    removed = 0.0
    replaced = 0.0
    for start, end, _n_spans, total_replacement in merge_cut_spans(
            cuts, default_replacement=replacement_duration):
        beep_block_start = start - removed + replaced
        if processed_time < beep_block_start:
            break
        if processed_time < beep_block_start + total_replacement:
            return start
        removed += end - start
        replaced += total_replacement
    return processed_time + removed - replaced


def _remap_chapters_for_recut(chapters, previous_cuts, new_cuts,
                               replacement_duration, original_duration,
                               new_duration):
    """Project stored chapters-JSON chapters onto the recut timeline.

    chapters carry startTime in seconds (Podcasting 2.0; ms conversion happens
    only in embedded_chapters.render_ffmetadata) on the previous processed
    timeline. previous_cuts and new_cuts are in original-episode coordinates, so
    each start goes previous-processed -> original -> recut timeline.

    Mirrors embedded_chapters.remap_chapters: a chapter whose whole span sits
    inside a new cut is dropped (its span folds into its predecessor), and one
    left closer than MIN_CHAPTER_SECONDS to its successor is dropped as a
    sliver. Titles, urls and other keys carry through untouched."""
    ordered = sorted(chapters, key=lambda ch: float(ch.get('startTime', 0)))
    orig_starts = [
        _unadjust_timestamp(float(ch.get('startTime', 0)), previous_cuts,
                            replacement_duration)
        for ch in ordered
    ]
    remapped = []
    for i, ch in enumerate(ordered):
        orig_start = orig_starts[i]
        orig_end = (orig_starts[i + 1] if i + 1 < len(ordered)
                    else original_duration)
        if span_inside_any_cut(orig_start, orig_end, new_cuts):
            continue
        remapped.append(
            (adjust_timestamp(orig_start, new_cuts, replacement_duration), ch))
    survivors = [
        (start, ch) for i, (start, ch) in enumerate(remapped)
        if (remapped[i + 1][0] if i + 1 < len(remapped) else new_duration)
        - start >= MIN_CHAPTER_SECONDS
    ]
    out = []
    for start, ch in survivors:
        # Same output shape as ChaptersGenerator: integer seconds, minimum 1.
        new_start = max(1, int(round(start)))
        if out and new_start <= out[-1]['startTime']:
            continue
        out.append({**ch, 'startTime': new_start})
    return out


CHAPTER_TRIM_COVER_TOLERANCE = 1.0


def pending_chapter_trim(markers):
    """True when a chapter-derived trim marker still awaits its recut validation."""
    return any(
        m.get('detection_stage') == DESCRIPTION_CHAPTER_STAGE
        and m.get('source') in CHAPTER_TRIM_SOURCES and 'validation' not in m
        for m in markers or [])


def _queue_chapter_trim(slug, episode_id, chapters, podcast_row, all_cuts,
                        replacement_duration, audio_duration, original_duration,
                        markers, source, original_timeline=False, needs_recut=True, skip_starts=()):
    """Add a trim marker per chapter matching the feed rule (first only in to_end mode); True when any added.

    Chapters in skip_starts never match; needs_recut False means the markers are added before the cut.
    """
    pattern = (podcast_row or {}).get('description_trim_pattern')
    mode = (podcast_row or {}).get('description_trim_mode') or TO_END
    if not pattern or markers is None or not original_duration:
        return False
    if original_timeline:
        spans = chapter_trim_spans(chapters, pattern, mode, original_duration, skip_starts)
    else:
        processed_duration = audio_duration or adjust_timestamp(
            original_duration, all_cuts or [], replacement_duration)
        spans = []
        for start_p, end_p, title in chapter_trim_spans(
                chapters, pattern, mode, processed_duration, skip_starts):
            start = _unadjust_timestamp(start_p, all_cuts or [], replacement_duration)
            end = (original_duration if end_p >= processed_duration
                   else _unadjust_timestamp(end_p, all_cuts or [], replacement_duration))
            spans.append((start, end, title))
    tol = CHAPTER_TRIM_COVER_TOLERANCE
    uncovered = [
        (start, end, title) for start, end, title in spans
        if end > start and not any(
            m.get('detection_stage') == DESCRIPTION_CHAPTER_STAGE
            and m['start'] <= start + tol and m['end'] >= end - tol for m in markers)]
    if not uncovered:
        return False
    # The recut needs the retained original; without it the marker would sit uncut.
    if needs_recut and not db.resolve_keep_original_audio(slug, podcast_row):
        audio_logger.info(
            f"[{slug}:{episode_id}] Chapter trim: '{uncovered[0][2]}' matched but original "
            f"audio is not retained; no recut")
        return False
    for start, end, title in uncovered:
        markers.append({
            'start': start, 'end': end, 'category': 'outro', 'confidence': 1.0,
            'detection_stage': DESCRIPTION_CHAPTER_STAGE, 'sponsor': None,
            'reason': f'Chapter: {title}', 'source': source, 'trim_mode': mode,
        })
        audio_logger.info(
            f"[{slug}:{episode_id}] Chapter trim: "
            f"{'queued recut for' if needs_recut else 'cutting'} {start:.1f}-{end:.1f} ({title})")
    return True


def pre_cut_chapter_trim_markers(slug, episode_id, audio_path, podcast_row, download_outcome,
                                 upstream_chapters_url=None):
    """Trim markers for the feed rule matched on the original's publisher chapters, or []."""
    probed = probe_chapters(str(audio_path)) or []
    chapters = (_publisher_chapter_entries(probed)
                if len(probed) >= MIN_PRESERVED_CHAPTERS or any(c.get('_id3_id') for c in probed)
                else [])
    if not chapters:
        url = upstream_chapters_url
        fetched = fetch_upstream_chapters(
            url, user_agent=settled_download_user_agent(download_outcome, podcast_row),
            fallback_user_agent=feed_user_agent(podcast_row)) if url else None
        chapters = fetched if fetched and len(fetched) >= MIN_PRESERVED_CHAPTERS else []
    if not chapters:
        return []
    duration = get_audio_duration(audio_path)
    markers = []
    if not _queue_chapter_trim(
            slug, episode_id, chapters, podcast_row, [], 0.0, duration, duration, markers,
            'upstream_chapter', original_timeline=True, needs_recut=False):
        return []
    action = db.resolve_segment_actions(slug, podcast=podcast_row).get(
        normalize_segment_category(markers[0]['category']))
    if is_keep_like(action):
        audio_logger.info(
            f"[{slug}:{episode_id}] Chapter matched but the Outro action is '{action}', "
            f"which does not cut; processing normally")
        return []
    return markers


def _ad_chapter_count(chapters):
    return len(chapters) - len(strip_ad_chapters(chapters))


def _publisher_chapter_entries(publisher):
    entries = []
    for index, chapter in enumerate(publisher):
        entry = {key: value for key, value in chapter.items()
                 if key in ('title', 'url', 'img', '_id3_id', '_id3_end')}
        entry['startTime'] = (round(chapter['start'], 3) if chapter.get('_id3_id')
                              else max(1, int(round(chapter['start']))))
        entry['title'] = chapter.get('title') or f'Chapter {index + 1}'
        image = chapter.get('_id3_image')
        if image is not None:
            entry['_id3_image'] = image
        entries.append(entry)
    return entries


def _publish_chapters(slug, episode_id, chapters_json, merged, all_cuts,
                      audio_path, audio_duration, embed, label, pending_assets):
    """Validate embedded chapters before staging their JSON and cut map."""
    if embed and audio_path:
        embedded = embed_chapters(str(audio_path), public_chapters(merged, for_embedding=True),
                                  duration=audio_duration)
        if not embedded and any(ch.get('_id3_id') for ch in merged):
            raise ChapterTagError('Publisher chapters could not be embedded')
    pending_assets.update(chapters={**chapters_json, 'chapters': merged},
                          applied_cuts=all_cuts or [])
    audio_logger.info(
        f"[{slug}:{episode_id}] {label}, {_ad_chapter_count(merged)} ad "
        f"chapter entries")


def _remap_stored_chapters(slug, episode_id, all_cuts, replacement_duration,
                            previous_cuts, original_duration,
                            audio_path=None, audio_duration=None,
                            markers=None, podcast_row=None, *, pending_assets):
    """Stage recut chapters, refusing unsafe publisher metadata changes."""
    rich_source = False
    try:
        chapters_json = storage.get_chapters_json(slug, episode_id)
        stored = (chapters_json or {}).get('chapters') or []
        # Stale ad chapters are rebuilt from the recut's markers, never remapped.
        chapters = strip_ad_chapters(stored)
        rich_source = ((chapters_json or {}).get(ID3_CHAPTER_SOURCE_KEY) == 'id3'
                       or any(ch.get('_id3_id') for ch in chapters))
        source_entries = []
        if rich_source:
            publisher = probe_chapters(str(audio_path)) if audio_path else None
            if publisher is None:
                raise ChapterTagError('Publisher chapter metadata is unavailable')
            source_entries = _publisher_chapter_entries([ch for ch in publisher if ch.get('_id3_id')])
            chapters = [ch for ch in chapters if not ch.get('_id3_id')]
            chapters_json = {**(chapters_json or {}), ID3_CHAPTER_SOURCE_KEY: 'id3'}
        had_ads = len(stored) != len(chapters)
        # had_ads still writes: the stale entries must leave the JSON and ID3
        # even when nothing replaces them.
        nothing_stored = not chapters and not had_ads and not rich_source
        if nothing_stored and not markers:
            return
        ad_config = resolve_ad_chapter_config(
            db, podcast_row or db.get_podcast_by_slug(slug))
        if nothing_stored and ad_config is None:
            return
        # One resolved duration for both the JSON sliver filter and the ID3
        # embed, so served and embedded chapters trim against the same tail
        # bound: caller's value, then a probe of the file, then arithmetic.
        resolved_duration = audio_duration
        if resolved_duration is None and audio_path:
            resolved_duration = get_audio_duration(audio_path)
        if resolved_duration is None and original_duration:
            resolved_duration = adjust_timestamp(
                original_duration, all_cuts, replacement_duration)
        if previous_cuts is None:
            # No authoritative previous cuts: the topic chapters keep their old
            # timestamps, but the ad entries are rebuilt from this recut's own
            # cut list instead of being left on the previous timeline.
            merged = merge_ad_chapters(sorted(chapters + source_entries, key=lambda ch: ch['startTime']), markers, all_cuts or [],
                                       resolved_duration, replacement_duration,
                                       ad_config)
            if merged == stored:
                return
            if audio_path and not embed_chapters(
                    str(audio_path), public_chapters(merged, for_embedding=True),
                    duration=resolved_duration):
                if any(ch.get('_id3_id') for ch in merged):
                    raise ChapterTagError('Publisher chapters could not be embedded')
                audio_logger.warning(
                    f"[{slug}:{episode_id}] Chapter embed failed after recut; "
                    f"keeping previous chapters JSON and embedded ID3")
                return
            # Chapters alone: all_cuts is not the list these topic chapters sit
            # on, so it must not become the authoritative one.
            updated_chapters = {**(chapters_json or {'version': '1.2.0'}), 'chapters': merged}
            pending_assets['chapters'] = updated_chapters
            if rich_source and not chapters:
                pending_assets['applied_cuts'] = all_cuts or []
            audio_logger.info(
                f"[{slug}:{episode_id}] Rebuilt {_ad_chapter_count(merged)} ad "
                f"chapter entries without a remap (no authoritative previous cuts)")
            return
        if not original_duration:
            audio_logger.warning(
                f"[{slug}:{episode_id}] No original duration for chapter "
                f"remap; keeping previous chapters JSON")
            return
        remapped = _remap_chapters_for_recut(
            chapters, previous_cuts, all_cuts or [],
            replacement_duration, original_duration, resolved_duration)
        remapped = sorted(remapped + source_entries, key=lambda ch: ch['startTime'])
        merged = merge_ad_chapters(remapped, markers, all_cuts or [],
                                   resolved_duration, replacement_duration,
                                   ad_config)
        if not merged and not had_ads and not rich_source:
            audio_logger.warning(
                f"[{slug}:{episode_id}] Chapter remap swallowed every "
                f"chapter; keeping previous chapters JSON")
            return
        # Embed first, save JSON only after it succeeds: if the embed fails, the
        # served JSON and embedded ID3 must both stay the old matching set (#523 was
        # the reverse order). This replaces the cut step's remapped chapters, not a
        # second remap: embed_chapters writes timestamps as-is, returns False for
        # ffmpeg/OS errors, and raises on unsafe metadata.
        if audio_path:
            if not embed_chapters(str(audio_path), public_chapters(merged, for_embedding=True),
                                  duration=resolved_duration):
                if rich_source:
                    raise ChapterTagError('Publisher chapters could not be embedded')
                audio_logger.warning(
                    f"[{slug}:{episode_id}] Chapter embed failed after recut; "
                    f"keeping previous chapters JSON and embedded ID3")
                return
        # The remapped JSON lives on the recut timeline defined by all_cuts; both
        # persist in one DB write so a failure cannot pair fresh chapters with a
        # stale cut list (which would make the next remap use the wrong cuts).
        updated_chapters = {**(chapters_json or {'version': '1.2.0'}), 'chapters': merged}
        pending_assets.update(chapters=updated_chapters, applied_cuts=all_cuts or [])
        audio_logger.info(
            f"[{slug}:{episode_id}] Remapped {len(chapters)} stored "
            f"chapter(s) -> {len(merged)} onto the recut timeline "
            f"(no AI call)")
    except ChapterTagError:
        raise
    except Exception as e:
        if rich_source:
            raise ChapterTagError('Publisher chapter assets could not be prepared') from e
        audio_logger.warning(
            f"[{slug}:{episode_id}] Failed to remap stored chapters after "
            f"recut; keeping previous chapters JSON: {e}")


_embed_locks = {}
_embed_locks_guard = threading.Lock()


@contextmanager
def _episode_embed_lock(key):
    """Serialize chapter embeds per episode; the entry is dropped once idle."""
    with _embed_locks_guard:
        lock, waiters = _embed_locks.get(key, (threading.Lock(), 0))
        _embed_locks[key] = (lock, waiters + 1)
    try:
        with lock:
            yield
    finally:
        with _embed_locks_guard:
            lock, waiters = _embed_locks[key]
            if waiters > 1:
                _embed_locks[key] = (lock, waiters - 1)
            else:
                del _embed_locks[key]


def _plan_ad_chapter_rebuild(slug, episode_id, markers, episode=None, *, probe=True):
    """What an ad-chapter rebuild would write, or None when the stored chapters already match or cannot be judged.

    With probe=False a duration that only ffprobe could give answers "changed" (merged and duration None)."""
    if episode is None:
        episode = db.get_episode(slug, episode_id)
    if not episode or episode.get('status') != EpisodeStatus.PROCESSED.value:
        return None
    chapters_json = (storage.get_chapters_json(slug, episode_id)
                     or {'version': '1.2.0', 'chapters': []})
    current = chapters_json.get('chapters') or []
    has_ad_entries = len(strip_ad_chapters(current)) != len(current)
    # A keep marker could refresh to mark below if the feed's action for
    # its category changed since this marker was stamped.
    could_add = any(is_keep_like(m.get('action_applied')) or is_pending_review(m)
                    for m in markers or [])
    # Nothing stored to clear and no marker that could produce an entry:
    # skip the podcast row and settings reads entirely.
    if not has_ad_entries and not could_add:
        return None
    ad_config = resolve_ad_chapter_config(db, db.get_podcast_by_slug(slug))
    # Disabled with nothing to strip: no file probe, no write.
    if ad_config is None and not has_ad_entries:
        return None
    # Not persisted: refreshed only for this rebuild's chapters, not
    # written back to ad_markers_json.
    markers = refresh_keep_like_markers(markers, ad_config.actions) if ad_config else markers
    cuts = storage.get_applied_cuts(slug, episode_id)
    if cuts is None:
        # Unknown cut list, not an empty one: ad spans would be placed at
        # original-episode offsets. Leave the stored set alone.
        audio_logger.info(
            f"[{slug}:{episode_id}] Ad chapter rebuild skipped: no "
            f"authoritative applied cuts persisted")
        return None
    path = storage.get_episode_path(slug, episode_id,
                                    version=episode.get('processed_version'))
    exists = path.exists()
    duration = episode.get('new_duration')
    if duration is None and exists:
        if not probe:
            return {'chapters_json': chapters_json, 'merged': None, 'path': path,
                    'exists': exists, 'duration': None}
        duration = get_audio_duration(str(path))
    merged = merge_ad_chapters(current, markers, cuts, duration,
                               get_replacement_duration(), ad_config)
    if merged == current:
        return None
    return {'chapters_json': chapters_json, 'merged': merged, 'path': path,
            'exists': exists, 'duration': duration}


def ad_chapters_would_change(slug, episode_id, markers, episode=None) -> bool:
    """True when rebuilding the ad chapters from `markers` would change them; read-only, no ffprobe.

    An unprocessed episode, an error, or a duration only ffprobe could give answers True."""
    try:
        if episode is None:
            episode = db.get_episode(slug, episode_id)
        if not episode or episode.get('status') != EpisodeStatus.PROCESSED.value:
            return True
        return _plan_ad_chapter_rebuild(
            slug, episode_id, markers, episode, probe=False) is not None
    except Exception as e:
        audio_logger.warning(
            f"[{slug}:{episode_id}] Ad chapter change check failed: {e}")
        return True


class AdChapterRebuildError(RuntimeError):
    """An ad-chapter rebuild that had something to write failed; the previous chapters stand."""


def rebuild_ad_chapters(slug, episode_id, markers, episode=None, *,
                        raise_on_failure=False) -> bool:
    """Rebuild ad chapters from `markers` without touching the audio cut.

    episode is the already-loaded episodes row, if any. Returns True when the
    stored chapter set changed. Never raises by default, so False also covers a
    failed embed; with raise_on_failure a failure raises AdChapterRebuildError
    instead, and False only means nothing needed writing.
    """
    try:
        plan = _plan_ad_chapter_rebuild(slug, episode_id, markers, episode)
        if plan is None:
            return False
        chapters_json, merged = plan['chapters_json'], plan['merged']
        path, exists, duration = plan['path'], plan['exists'], plan['duration']

        with _episode_embed_lock((slug, episode_id)):
            # Embed first: a failed embed must leave the served JSON matching
            # the ID3 already in the file.
            if exists and not embed_chapters(str(path), public_chapters(merged, for_embedding=True),
                                             duration=duration):
                audio_logger.warning(
                    f"[{slug}:{episode_id}] Ad chapter embed failed; "
                    f"keeping previous chapters")
                if raise_on_failure:
                    raise AdChapterRebuildError(
                        'Could not embed the ad chapters in the audio file; '
                        'the previous chapters were kept')
                return False
            storage.save_chapters_json(slug, episode_id,
                                       {**chapters_json, 'chapters': merged})
            common._refresh_rss_for_slug(slug, episode_id)
            audio_logger.info(
                f"[{slug}:{episode_id}] Rebuilt ad chapters "
                f"({len(merged)} entries, no AI call)")
            return True
    except AdChapterRebuildError:
        raise
    except Exception as e:
        audio_logger.warning(
            f"[{slug}:{episode_id}] Ad chapter rebuild failed: {e}")
        if raise_on_failure:
            raise AdChapterRebuildError(f'Ad chapter rebuild failed: {e}') from e
        return False


def _generate_assets(slug, episode_id, segments, all_cuts, episode_description,
                      podcast_name, episode_title, regenerate_chapters=True,
                      audio_path=None, audio_duration=None,
                      previous_cuts=None, original_duration=None,
                      podcast_row=None, run_stats=None, markers=None,
                      download_outcome=None, prefer_publisher_chapters=False):
    """Pipeline stage: generate VTT transcript and chapters.

    regenerate_chapters=False skips the chapter step, whose topic-boundary
    detection is the one LLM call here. Recut uses it to stay AI-free: existing
    chapters are remapped onto the new cut list (arithmetic via
    _remap_stored_chapters, using previous_cuts and original_duration) and can
    be refreshed with the manual Regenerate Chapters action.

    audio_path, when given, is the final processed MP3; generated chapters are
    also embedded as ID3v2 frames for players that ignore podcast:chapters JSON
    (#523). audio_duration (seconds) saves the embed a re-probe.

    podcast_row, when given, is the already-fetched podcasts row, avoiding a
    second get_podcast_by_slug just to resolve the chapters mode and ad-chapter
    config. None (e.g. recut) falls back to fetching it.

    original_duration, when given, also gates and feeds the 'auto'-mode upstream
    podcast:chapters JSON fetch (#560); unset skips that fetch and an
    embedded-chapter shortfall falls straight through to generation.

    run_stats, when given, records chapters_degraded and
    chapters_degraded_reason if generation degrades to a fallback set.

    markers, when given, builds topic-boundary hints for the generator prompt
    (chapters_generator.build_segment_hints, AI branch only) and rebuilds the ad
    chapters on every chapter-producing path.

    prefer_publisher_chapters probes embedded and upstream chapters in 'generate' mode too.
    """
    from transcript_generator import TranscriptGenerator
    from chapters_generator import ChaptersGenerator

    def record_chapters_source(source):
        # Only runs that opted into publisher assets stamp where the chapters came from.
        if prefer_publisher_chapters and run_stats is not None:
            run_stats['chapters_source'] = source

    pending_assets = {}
    publish_assets = True
    preserving_source = False
    try:
        vtt_enabled = db.get_setting('vtt_transcripts_enabled')
        transcript_gen = TranscriptGenerator()

        # Each cut is replaced by the beep, so post-cut timestamps shift by
        # (cut - beep) per cut, not the full cut length.
        replacement_duration = get_replacement_duration()

        # Successful asset publication includes final segments even when VTT is disabled.
        final_segments = transcript_gen.compute_final_segments(segments, all_cuts, replacement_duration)
        pending_assets['final_segments'] = final_segments

        if vtt_enabled is None or vtt_enabled.lower() == 'true':
            vtt_content = transcript_gen.generate_vtt(segments, all_cuts, replacement_duration)
            if vtt_content and len(vtt_content) > 10:
                pending_assets['transcript_vtt'] = vtt_content
                audio_logger.info(f"[{slug}:{episode_id}] Generated VTT transcript")

        processed_text = transcript_gen.generate_text(segments, all_cuts, replacement_duration)
        if processed_text:
            pending_assets['transcript_text'] = processed_text

        chapters_enabled = db.get_setting('chapters_enabled')
        if not regenerate_chapters or chapters_enabled is None or chapters_enabled.lower() == 'true':
            with common._measure_run_stage('chapters'):
                if not regenerate_chapters:
                    audio_logger.info(f"[{slug}:{episode_id}] Skipping chapter regeneration (no AI call)")
                    _remap_stored_chapters(slug, episode_id, all_cuts,
                                           replacement_duration, previous_cuts,
                                           original_duration,
                                           audio_path=audio_path,
                                           audio_duration=audio_duration,
                                           markers=markers, podcast_row=podcast_row, pending_assets=pending_assets)
                else:
                    if podcast_row is None:
                        podcast_row = db.get_podcast_by_slug(slug)
                    chapters_mode = resolve_chapters_mode(podcast_row, db=db)
                    if chapters_mode == CHAPTERS_MODE_OFF:
                        audio_logger.info(f"[{slug}:{episode_id}] Chapters mode 'off'; skipping chapter step")
                        return
                    ad_config = resolve_ad_chapter_config(db, podcast_row)
                    # 'auto' probes the PROCESSED file: the ffmpeg cut step already
                    # remapped publisher ID3 CHAP frames onto the cut timeline
                    # (audio_processor.py), so the probe returns the remapped list.
                    # 'generate' never probes and always falls through to the generator.
                    publisher = []
                    use_publisher = prefer_publisher_chapters or chapters_mode == CHAPTERS_MODE_AUTO
                    if use_publisher and audio_path:
                        publisher = probe_chapters(str(audio_path))
                        if publisher is None:
                            # Probe failed (e.g. transient ffprobe error), not "no
                            # chapters" (embedded_chapters.probe_chapters). Falling
                            # through to generate+embed would overwrite the ID3 frames
                            # the cut step wrote correctly (the failure mode #500
                            # prevents). Skip the chapter step this run instead.
                            audio_logger.warning(
                                f"[{slug}:{episode_id}] Chapter probe failed after "
                                f"cut; skipping chapter step this run")
                            return
                    preserving_source = any(ch.get('_id3_id') for ch in publisher)
                    if len(publisher) >= MIN_PRESERVED_CHAPTERS or preserving_source:
                        entries = _publisher_chapter_entries(publisher)
                        chapters_json = {'version': '1.2.0', 'chapters': entries}
                        if preserving_source:
                            chapters_json[ID3_CHAPTER_SOURCE_KEY] = 'id3'
                        base = chapters_json['chapters']
                        _queue_chapter_trim(slug, episode_id, base, podcast_row, all_cuts,
                                            replacement_duration, audio_duration,
                                            original_duration, markers, 'upstream_chapter')
                        merged = merge_ad_chapters(base, markers, all_cuts or [],
                                                   audio_duration, replacement_duration,
                                                   ad_config)
                        # The cut step already embedded the publisher frames, so the
                        # re-embed only runs when ad entries were added on top.
                        _publish_chapters(
                            slug, episode_id, chapters_json, merged, all_cuts,
                            audio_path, audio_duration, merged != base,
                            f"Preserved {len(publisher)} publisher chapter(s) (no AI call)", pending_assets=pending_assets)
                        record_chapters_source('id3')
                        return
                    # Embedded chapters came up short. Some feeds publish chapters only
                    # as a separate podcast:chapters JSON file (#560), captured at RSS
                    # refresh as episodes.upstream_chapters_url; try it before
                    # generating. A failed probe above skips the run to protect embedded
                    # ID3 frames, but a failed fetch (None) has no such risk, so it falls
                    # through to the generator: an unreachable file must not block chapters.
                    if use_publisher and original_duration:
                        episode_row = db.get_episode(slug, episode_id)
                        upstream_url = (episode_row or {}).get('upstream_chapters_url')
                        if upstream_url:
                            fetched = fetch_upstream_chapters(
                                upstream_url,
                                user_agent=settled_download_user_agent(download_outcome, podcast_row),
                                fallback_user_agent=feed_user_agent(podcast_row))
                            if fetched is not None:
                                remapped = _remap_chapters_for_recut(
                                    fetched, [], all_cuts or [], replacement_duration,
                                    original_duration, audio_duration)
                                if len(remapped) >= MIN_PRESERVED_CHAPTERS:
                                    chapters_json = chapters_document(remapped)
                                    _queue_chapter_trim(
                                        slug, episode_id, fetched, podcast_row, all_cuts,
                                        replacement_duration, audio_duration,
                                        original_duration, markers, 'upstream_chapter',
                                        original_timeline=True)
                                    merged = merge_ad_chapters(
                                        chapters_json['chapters'], markers,
                                        all_cuts or [], audio_duration,
                                        replacement_duration, ad_config)
                                    # Unlike the embedded-preserve path above, the
                                    # served file has no chapter frames yet, so this
                                    # always embeds.
                                    _publish_chapters(
                                        slug, episode_id, chapters_json, merged,
                                        all_cuts, audio_path, audio_duration, True,
                                        f"Preserved {len(remapped)} upstream JSON "
                                        f"chapter(s) (no AI call)", pending_assets=pending_assets)
                                    record_chapters_source('upstream')
                                    return
                    if llm_disabled():
                        # Nothing is attempted, so nothing is degraded.
                        merged = merge_ad_chapters([], markers, all_cuts or [],
                                                   audio_duration, replacement_duration,
                                                   ad_config)
                        if merged:
                            _publish_chapters(
                                slug, episode_id, {'version': '1.2.0'}, merged, all_cuts,
                                audio_path, audio_duration, True,
                                "LLM disabled; kept ad chapters (no AI call)",
                                pending_assets=pending_assets)
                        else:
                            audio_logger.info(
                                f"[{slug}:{episode_id}] LLM disabled; no chapters generated")
                        return
                    record_chapters_source('generated')
                    chapters_gen = None
                    chapter_setup_failed = False
                    try:
                        chapters_gen = ChaptersGenerator()
                        clear_fallback(episode_id, PASS_CHAPTER_GENERATION)
                        chapters = chapters_gen.generate_chapters(
                            segments,
                            episode_description=episode_description,
                            ads_removed=all_cuts,
                            podcast_name=podcast_name,
                            episode_title=episode_title,
                            episode_id=episode_id,
                            replacement_duration=replacement_duration,
                            segment_markers=markers,
                            slug=slug,
                            chapter_notes=(podcast_row or {}).get('chapter_notes'),
                            language=get_pattern_language(db, slug) or 'auto',
                            show_notes_chapters=resolve_show_notes_chapters(podcast_row),
                        )
                    except ProviderRateLimitedError as e:
                        # The audio is already cut, so hold the queue and publish ad
                        # chapters only rather than failing the run.
                        hold_until = None
                        try:
                            hold_until = hold_queue_for_provider_limit(
                                db, e, slug=slug, episode_id=episode_id,
                                podcast_name=podcast_name, phase='chapters')
                        except Exception:
                            audio_logger.exception(
                                f"[{slug}:{episode_id}] Failed to record the rate-limit hold")
                        chapters = None
                        chapters_gen.chapters_degraded = True
                        chapters_gen.chapters_degradation_reason = hold_message(hold_until, e)
                    except (ProviderAccountChangedError, *STOP_EXCEPTIONS):
                        raise
                    except Exception:
                        audio_logger.exception(
                            f"[{slug}:{episode_id}] Chapter generation setup failed")
                        chapters = None
                        chapter_setup_failed = True
                    chapters_degraded = chapter_setup_failed or bool(
                        chapters_gen and chapters_gen.chapters_degraded)
                    chapters_degraded_reason = (
                        'Chapter generation failed. Check Settings > AI Models and try again.'
                        if chapter_setup_failed else
                        chapters_gen.chapters_degradation_reason if chapters_gen else None)
                    if run_stats is not None and chapters_degraded:
                        run_stats['chapters_degraded'] = True
                        run_stats['chapters_degraded_reason'] = chapters_degraded_reason
                    topic = (chapters or {}).get('chapters') or []
                    # Show-notes titles are the hosts' own and would match trim rules too often.
                    _queue_chapter_trim(slug, episode_id, topic, podcast_row, all_cuts,
                                        replacement_duration, audio_duration,
                                        original_duration, markers, 'generated_chapter',
                                        skip_starts=chapters_gen.show_notes_starts
                                        if chapters is not None else ())
                    merged = merge_ad_chapters(topic, markers, all_cuts or [],
                                               audio_duration, replacement_duration,
                                               ad_config)
                    if merged:
                        _publish_chapters(
                            slug, episode_id, chapters or {'version': '1.2.0'}, merged,
                            all_cuts, audio_path, audio_duration, True,
                            f"Generated {len(topic)} chapters", pending_assets=pending_assets)
    except (ProviderAccountChangedError, *STOP_EXCEPTIONS, ChapterTagError):
        publish_assets = False
        raise
    except Exception as e:
        if preserving_source:
            publish_assets = False
            raise ChapterTagError('Publisher chapter assets could not be prepared') from e
        audio_logger.warning(f"[{slug}:{episode_id}] Failed to generate Podcasting 2.0 assets: {e}")

    finally:
        if publish_assets and pending_assets:
            for chapter in pending_assets.get('chapters', {}).get('chapters', []):
                image = chapter.pop('_id3_image', None)
                if image is not None:
                    image_url = storage.save_chapter_image(slug, episode_id, image)
                    if image_url:
                        chapter['img'] = image_url
            db.save_processing_assets(slug, episode_id, pending_assets)
