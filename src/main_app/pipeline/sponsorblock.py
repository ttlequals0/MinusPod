"""YouTube acquisition: yt-dlp download, captions, SponsorBlock marks, run mode."""
import json
import logging
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import timedelta

from main_app.pipeline import common, keep_rules
from main_app.pipeline.shared import audio_processor, db, sponsor_service, storage
from config import MAX_EPISODE_RETRIES, PROCESSING_MODE_PATTERNS, PROCESSING_MODE_SPONSORBLOCK
from storage import PathContainmentError
from reprocess_modes import FORCE_TRANSCRIBE_MODES, transcribes_audio_on_request
from utils.constants import EpisodeStatus
from utils.errors import YouTubeAccessBlockedError, YouTubeVideoUnavailableError
from utils.json_fields import load_json_list
from utils.language import get_feed_language_override, get_pattern_language
from utils.markers import parse_ad_markers
from utils.time import overlap_ratio, utc_now, utc_now_iso
from utils.youtube_fields import MIDNIGHT_ONLY, PLACEHOLDER_TITLES
from youtube import captions, download, metadata, sponsorblock, watch, ytdlp
from youtube import settings as yt_settings
from youtube.settings import YouTubeSettings, llm_on_top

audio_logger = logging.getLogger('podcast.audio')
MARK_COVER_RATIO = 0.5

# Backoff before a failed run on an early-published episode is tried again; the last gap repeats.
FOLLOW_UP_RETRY_GAPS = (timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=30))


class SponsorBlockDeferred(Exception):
    """No usable SponsorBlock marks yet: the run steps aside; keep_state leaves the watch state untouched."""

    def __init__(self, reason, next_check_at, keep_state=False):
        super().__init__(reason)
        self.next_check_at = next_check_at
        self.keep_state = keep_state


@dataclass
class YouTubeRun:
    audio_path: str
    segments: list
    markers: list
    note: str | None
    mode: str
    resolved: YouTubeSettings
    seen_uuids: list = field(default_factory=list)

    @property
    def marks_only(self) -> bool:
        """The run cuts from marks or saved patterns and skips the LLM."""
        return self.mode in (PROCESSING_MODE_SPONSORBLOCK, PROCESSING_MODE_PATTERNS)


def _retry_at(episode_data, resolved) -> str:
    """Next watcher check after a deferral: probe interval while probing, else the watch interval."""
    if (episode_data or {}).get('sb_state') in ('waiting', 'probing'):
        gap = timedelta(minutes=resolved.probe_interval_minutes)
    else:
        gap = timedelta(hours=resolved.watch_interval_hours)
    return (utc_now() + gap).isoformat()


def _fill_metadata(slug, episode_id, episode_data, info, metadata_lang=None):
    """Backfill the description and a full publish time that flat listings lack."""
    fields = metadata.fill_fields(episode_data, info, replace_title=bool(metadata_lang))
    db.upsert_episode(slug, episode_id, yt_metadata_at=utc_now_iso(), **fields)


def _name_marks(markers, segments):
    """Stamp each mark with the registry sponsor its caption text names, else its category label."""
    for marker in markers:
        found = None
        if marker['category'] == 'sponsor' and segments:
            text = ' '.join(seg.get('text', '') for seg in segments
                            if seg.get('end', 0) >= marker['start'] and seg.get('start', 0) <= marker['end'])
            found = sponsor_service.find_sponsor_in_text(text.strip())
        marker['sponsor'] = found or sponsorblock.SPONSORBLOCK_CATEGORY_LABELS.get(marker['category'])
        if not found:
            marker['label_sponsor'] = True


def _fetch_retained_captions(slug, episode_id, video_id, language, fallback_language=None):
    """Captions for a run that reuses retained audio; a failed fetch leaves the run captionless."""
    try:
        path = download.fetch_captions(video_id, language=language, fallback_language=fallback_language)
    except download.DownloadError as exc:
        audio_logger.warning(f"[{slug}:{episode_id}] Could not fetch YouTube captions, continuing without them "
                             f"(falls back to transcription when \"Transcribe when captions are missing\" is on): {exc}")
        return []
    if not path:
        return []
    try:
        return captions.load_segments(path)
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


def _record_video_id(slug, episode_id, episode_url, episode_data) -> str:
    video_id = metadata.video_id_of(episode_data, episode_url)
    if not video_id:
        raise Exception('YouTube episode has no video id')
    db.update_episode_sponsorblock(slug, episode_id, youtube_video_id=video_id)
    return video_id


def _download_failure(exc: download.DownloadError) -> Exception:
    """The error a failed download raises, typed so the retry logic reads YouTube's verdict, not the wording."""
    if exc.kind == download.KIND_BLOCKED:
        return YouTubeAccessBlockedError(
            f"{exc}; YouTube blocked the download (add YouTube cookies or a proxy if this persists)")
    if exc.kind == download.KIND_MEMBERS_ONLY:
        return YouTubeVideoUnavailableError(
            f"{exc}; members-only video: add cookies of a channel member, then reprocess")
    return Exception(str(exc))


def _copy_sibling_original(slug, episode_id, video_id):
    """(temp copy, sibling row) of another feed's finished original of this video, else (None, None)."""
    for sibling in db.find_youtube_siblings(video_id, slug):
        try:
            path = storage.get_original_path(sibling['slug'], sibling['episode_id'])
            if not path.exists():
                continue
            audio_path = common._copy_retained_original_to_temp(path)
        except (PathContainmentError, OSError) as exc:
            audio_logger.warning(f"[{slug}:{episode_id}] Could not reuse the original from feed "
                                 f"{sibling['slug']}, trying the next source: {exc}")
            continue
        audio_logger.info(f"[{slug}:{episode_id}] Reusing original audio from feed {sibling['slug']} "
                          f"(skipped download)")
        return audio_path, sibling
    return None, None


def _fill_from_sibling(slug, episode_id, episode_data, sibling):
    """Copy the description, title and publish time a download would have filled, where this row lacks them."""
    row = episode_data or {}
    fields = {}
    if sibling.get('description') and not row.get('description'):
        fields['description'] = sibling['description']
    if sibling.get('title') and row.get('title') in PLACEHOLDER_TITLES.values() \
            and sibling['title'] not in PLACEHOLDER_TITLES.values():
        fields['title'] = sibling['title']
    published = row.get('published_at')
    if sibling.get('published_at') and not MIDNIGHT_ONLY.match(str(sibling['published_at'])) \
            and (not published or MIDNIGHT_ONLY.match(str(published))):
        fields['published_at'] = sibling['published_at']
    if fields:
        db.upsert_episode(slug, episode_id, yt_metadata_at=utc_now_iso(), **fields)


def _language_key(slug):
    """What decides a transcript's language for a feed: its override and the resolved fallback language."""
    override = (get_feed_language_override(db, slug) or '').strip().lower() or None
    return override, get_pattern_language(db, slug)


def _reuse_sibling_transcript(slug, episode_id, sibling, want_captions):
    """Copy the sibling's transcript when this feed would have made the same one; its segments, else None."""
    sibling_slug, sibling_id = sibling['slug'], sibling['episode_id']
    source = 'youtube_captions' if want_captions else None
    if (sibling.get('transcript_source') or None) != source:
        return None
    if _language_key(slug) != _language_key(sibling_slug):
        return None
    text = db.get_original_transcript(sibling_slug, sibling_id)
    segments = db.get_original_segments(sibling_slug, sibling_id)
    if not text or not segments:
        return None
    storage.save_transcript(slug, episode_id, text)
    storage.save_original_transcript(slug, episode_id, text)
    storage.save_original_segments(slug, episode_id, segments)
    db.save_processing_assets(slug, episode_id, {'transcript_source': source})
    audio_logger.info(f"[{slug}:{episode_id}] Reusing {len(segments)} "
                      f"{'caption' if want_captions else 'transcribed'} segments from feed {sibling_slug}")
    return segments


def acquire_audio(slug, episode_id, video_id, episode_data, want_captions, language, metadata_lang=None,
                  fallback_language=None, fresh=False, reuse_transcript=False):
    """Working mp3 and caption segments: this feed's retained original, another feed's, else a yt-dlp download."""
    # fresh skips another feed's original; reuse_transcript lets it supply the transcript when this feed has none.
    original = storage.get_original_path(slug, episode_id)
    segments = []
    audio_path = None
    if original and os.path.exists(original):
        audio_logger.info(f"[{slug}:{episode_id}] Reusing retained original audio (skipped download)")
        audio_path = common._copy_retained_original_to_temp(original)
        if want_captions:
            segments = _fetch_retained_captions(slug, episode_id, video_id, language, fallback_language)
    elif not fresh:
        audio_path, sibling = _copy_sibling_original(slug, episode_id, video_id)
        if audio_path:
            _fill_from_sibling(slug, episode_id, episode_data, sibling)
            reused = (_reuse_sibling_transcript(slug, episode_id, sibling, want_captions)
                      if reuse_transcript and not storage.get_transcript(slug, episode_id) else None)
            if reused is not None:
                segments = reused if want_captions else []
            elif want_captions:
                segments = _fetch_retained_captions(slug, episode_id, video_id, language, fallback_language)
    if audio_path is None:
        common._publish_status('update_job_stage', slug, episode_id, 'downloading', 5)
        with common._measure_run_stage('download'):
            try:
                result = download.download(video_id, want_captions=want_captions, language=language,
                                           metadata_lang=metadata_lang, fallback_language=fallback_language)
            except download.DownloadError as exc:
                if exc.needs_update:
                    audio_logger.warning(f"[{slug}:{episode_id}] yt-dlp looks outdated; updating before retry")
                    ytdlp.update_after_failure(db, audio_logger, f"[{slug}:{episode_id}] ")
                raise _download_failure(exc) from exc
        work_dir = os.path.dirname(result.audio_path)
        try:
            _fill_metadata(slug, episode_id, episode_data, result.info, metadata_lang)
            if result.captions_error:
                audio_logger.warning(f"[{slug}:{episode_id}] Could not fetch YouTube captions, continuing without "
                                     f"them (falls back to transcription when \"Transcribe when captions are "
                                     f"missing\" is on): {result.captions_error}")
            fd, audio_path = tempfile.mkstemp(suffix='.mp3')
            os.close(fd)
            shutil.move(result.audio_path, audio_path)
            if want_captions:
                segments = captions.load_segments(result.captions_path)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
    return audio_path, segments


def acquire_passthrough_audio(slug, episode_id, episode_url, podcast, episode_data) -> str:
    """Audio for a pass-through run: no captions, no SponsorBlock lookup, never defers."""
    video_id = _record_video_id(slug, episode_id, episode_url, episode_data)
    language = (podcast or {}).get('language_override')
    audio_path, _ = acquire_audio(slug, episode_id, video_id, episode_data, False, language,
                                  ytdlp.feed_lang(db, language),
                                  fresh=(episode_data or {}).get('reprocess_mode') == 'full')
    return audio_path


def _add_note(note, tag) -> str:
    return f'{note},{tag}' if note else tag


def _keep_early_version(episode_data, manual, reason):
    """Defer instead of replacing an early-published episode with an uncut copy."""
    if sponsorblock.early_published(episode_data or {}) and not manual:
        raise SponsorBlockDeferred(reason, None, keep_state=True)


def acquire(slug, episode_id, episode_url, podcast, episode_data, reprocess_mode) -> YouTubeRun:
    """Get the audio, captions and SponsorBlock marks, and pick the run mode."""
    row = episode_data or {}
    resolved = yt_settings.resolve_feed(db, podcast)
    video_id = _record_video_id(slug, episode_id, episode_url, episode_data)
    language = (podcast or {}).get('language_override')
    # Captions are skipped outright when the run must transcribe, so marks are named from their category.
    transcribe_audio = transcribes_audio_on_request(reprocess_mode, row.get('reprocess_source'))
    want_captions = resolved.captions_as_transcript and not transcribe_audio and (
        reprocess_mode in FORCE_TRANSCRIBE_MODES or not storage.get_transcript(slug, episode_id))

    manual = bool(reprocess_mode) or row.get('reprocess_source') is not None
    exhausted = row.get('sb_state') == 'exhausted'
    forced = manual or exhausted
    # The early pattern pass: still waiting on SponsorBlock and never published, so cut known ads now.
    early_pass = watch.early_pass_allowed(resolved, podcast, row, manual)
    if not forced and sponsorblock.is_unreachable(db):
        gap = timedelta(minutes=resolved.probe_interval_minutes)
        raise SponsorBlockDeferred('SponsorBlock is unreachable', (utc_now() + gap).isoformat())

    reuse_transcript = not transcribe_audio and reprocess_mode not in FORCE_TRANSCRIBE_MODES
    # The positional pattern language is the caption fallback when the feed has no override and the video names none.
    audio_path, segments = acquire_audio(slug, episode_id, video_id, episode_data, want_captions, language,
                                         ytdlp.feed_lang(db, language),
                                         get_pattern_language(db, slug),
                                         fresh=reprocess_mode == 'full', reuse_transcript=reuse_transcript)
    try:
        duration = audio_processor.get_audio_duration(audio_path)
        with common._measure_run_stage('sponsorblock'):
            marks = sponsorblock.fetch_segments(video_id)
        markers, note = sponsorblock.to_markers(marks or [], duration)
        _name_marks(markers, segments)
        has_marks = bool(markers)
        no_captions = want_captions and not segments and not resolved.transcribe_fallback
        if no_captions:
            if has_marks:
                mode = 'sponsorblock'
            elif forced:
                _keep_early_version(episode_data, manual, 'No captions and transcription is off')
                mode = 'passthrough'
            elif early_pass and marks is not None:
                mode = PROCESSING_MODE_PATTERNS
            else:
                raise SponsorBlockDeferred('No captions and transcription is off', _retry_at(episode_data, resolved))
            note = _add_note(note, 'no_captions')
        elif has_marks and not (llm_on_top(podcast) or reprocess_mode in ('full', 'llm')):
            mode = 'sponsorblock'
        elif exhausted and not manual and not has_marks and not resolved.llm_at_ceiling:
            # Serve as published; a deferral would strand the terminal exhausted row (the watcher skips it).
            _keep_early_version(episode_data, manual, 'No SponsorBlock marks and no LLM run at the ceiling')
            mode = 'passthrough'
            note = _add_note(note, 'lookup_failed' if marks is None else 'no_marks')
        elif has_marks or forced:
            mode = 'llm'
        elif early_pass and marks is not None:
            mode = PROCESSING_MODE_PATTERNS
        elif sponsorblock.early_published(row) and row.get('sb_state') in watch.OPEN_STATES:
            # The marks the watcher saw are gone; the early version stays and the watch goes on.
            raise SponsorBlockDeferred('No SponsorBlock marks yet', _retry_at(episode_data, resolved))
        elif note == 'duration_mismatch' and not resolved.llm_fallback:
            # Persist the duration so the watcher sees the same mismatch and counts it as no marks.
            db.upsert_episode(slug, episode_id, original_duration=duration)
            raise SponsorBlockDeferred('SponsorBlock marks do not match the video', _retry_at(episode_data, resolved))
        elif marks is None:
            raise SponsorBlockDeferred('SponsorBlock request failed', _retry_at(episode_data, resolved))
        elif resolved.llm_fallback:
            mode = 'llm'
        else:
            raise SponsorBlockDeferred('No SponsorBlock marks yet', _retry_at(episode_data, resolved))
    except BaseException:
        if os.path.exists(audio_path):
            os.unlink(audio_path)
        raise
    if mode == PROCESSING_MODE_PATTERNS:
        note = _add_note(note, sponsorblock.EARLY_NOTE)
    audio_logger.info(f"[{slug}:{episode_id}] SponsorBlock: {len(markers)} segment(s), mode={mode}, "
                      f"captions={'yes' if segments else 'no'}")
    seen = sorted({seg['UUID'] for seg in marks or [] if seg.get('UUID')})
    return YouTubeRun(audio_path, segments, markers, note, mode, resolved, seen)


def _covered_by(ad, marks) -> bool:
    return any(overlap_ratio(m['start'], m['end'], ad['start'], ad['end']) >= MARK_COVER_RATIO for m in marks)


def merge_marks(yt_run, ads_to_remove, all_ads_with_validation, keep_ads, segment_actions):
    """Fold SponsorBlock marks into the post-validation ad lists; returns the lists plus the dropped count.

    Marks skip validation (its duration cap and refinement would alter them). A
    kept category still wins, and a mark outranks any detection it covers so
    learned patterns never double a row.
    """
    mark_keep, mark_cuts = keep_rules._partition_keep_ads(
        [dict(m) for m in yt_run.markers], segment_actions, None)
    kept = [ad for ad in all_ads_with_validation if not _covered_by(ad, mark_cuts)]
    dropped = len(all_ads_with_validation) - len(kept)
    if dropped:
        audio_logger.info(f"Dropped {dropped} detection(s) covered by SponsorBlock marks")
    ads_to_remove = sorted([ad for ad in ads_to_remove if not _covered_by(ad, mark_cuts)] + mark_cuts,
                           key=lambda x: x['start'])
    all_ads_with_validation = sorted(kept + mark_cuts, key=lambda x: x['start'])
    return ads_to_remove, all_ads_with_validation, keep_ads + mark_keep, dropped


def after_success(slug, episode_id, run: YouTubeRun, episode_data=None):
    """Persist the SponsorBlock watch state once the episode is published; never raises."""
    try:
        if run.mode == PROCESSING_MODE_PATTERNS:
            # The watch continues: state, attempts and the next check stay as the watcher set them.
            db.update_episode_sponsorblock(
                slug, episode_id, sb_last_error=None, sb_note=run.note, sb_segment_uuids=json.dumps([]),
                sb_seen_uuids=json.dumps(sorted(
                    set(load_json_list((episode_data or {}).get('sb_seen_uuids'))) | set(run.seen_uuids))))
            return
        prior = (episode_data or {}).get('sb_state')
        if run.markers:
            state = 'done'
        elif run.mode == 'passthrough':
            state = 'exhausted'
        elif prior in ('llm', 'exhausted'):
            state = prior
        else:
            state = 'llm'
        next_check = (watch.recheck_at(episode_data or {}, run.resolved, utc_now())
                      if state == 'done' else None)
        db.update_episode_sponsorblock(
            slug, episode_id, sb_state=state, sb_next_check_at=next_check, sb_last_error=None,
            sb_segment_uuids=json.dumps(sponsorblock.uuid_set(run.markers)), sb_note=run.note,
            sb_seen_uuids=json.dumps(sorted(
                set(load_json_list((episode_data or {}).get('sb_seen_uuids'))) | set(run.seen_uuids)
                | set(sponsorblock.uuid_set(run.markers)))))
    except Exception as exc:
        # The episode is already served; a failed settle must not mark it failed.
        audio_logger.warning(f"[{slug}:{episode_id}] Could not save SponsorBlock watch state: {exc}")


def keeps_early_version(error, episode_data) -> bool:
    """A real run failure on an early-published episode the watcher queued: the served version must stay."""
    return (bool(episode_data) and not isinstance(error, SponsorBlockDeferred)
            and sponsorblock.early_follow_up(episode_data))


def settle_failed_follow_up(slug, episode_id, episode_data, error):
    """Keep the served early version after a failed run and retry from the watch schedule."""
    retries = int((episode_data or {}).get('retry_count') or 0) + 1
    gave_up = retries >= MAX_EPISODE_RETRIES
    gap = FOLLOW_UP_RETRY_GAPS[min(retries, len(FOLLOW_UP_RETRY_GAPS)) - 1]
    db.upsert_episode(slug, episode_id, status=EpisodeStatus.PROCESSED.value, retry_count=retries,
                      error_message=None, rate_limited_since=None, deferred_at=None, deferred_service=None)
    db.update_episode_sponsorblock(
        slug, episode_id, sb_next_check_at=None if gave_up else (utc_now() + gap).isoformat(),
        sb_last_error='Run failed, early version kept')
    audio_logger.warning(
        f"[{slug}:{episode_id}] Run failed on an early-published episode; keeping the served version "
        f"and retrying from the SponsorBlock schedule: {type(error).__name__}: {error}")


def settle_passthrough(slug, episode_id, episode_data=None):
    """Persist the watch state of a pass-through episode that skipped the SponsorBlock lookup."""
    run = YouTubeRun(audio_path='', segments=[], markers=[], note=sponsorblock.PASSTHROUGH_NOTE, mode='passthrough', resolved=None)
    after_success(slug, episode_id, run, episode_data)


def cache_thumbnail(slug, episode_id, artwork_url):
    """Cache the video thumbnail so the served feed can emit itunes:image; never raises."""
    if not artwork_url:
        return
    try:
        if not storage.has_episode_artwork(slug, episode_id):
            # Reuse the URL-keyed cover the UI already cached rather than fetching it again.
            cached = storage.url_artwork_file(slug, artwork_url)
            if cached:
                storage.save_episode_artwork(slug, episode_id, cached[0].read_bytes(), cached[1])
            else:
                storage.download_episode_artwork(slug, episode_id, artwork_url)
    except Exception as exc:
        audio_logger.debug(f"[{slug}:{episode_id}] Thumbnail cache failed: {exc}")


def stamp_recut(slug, episode_id):
    """After a successful recut, record the SponsorBlock uuids now in the stored markers."""
    row = db.get_episode(slug, episode_id) or {}
    if not row.get('youtube_video_id'):
        return
    stored = [m for m in (parse_ad_markers(row.get('ad_markers_json')) or []) if m.get('source') == 'sponsorblock']
    db.update_episode_sponsorblock(slug, episode_id, sb_segment_uuids=json.dumps(sponsorblock.uuid_set(stored)))


def recut_ready(slug, episode_id) -> bool:
    """Whether a recut can run for this episode: retained original, saved segments, stored markers."""
    episode = db.get_episode(slug, episode_id) or {}
    if not storage.get_original_path(slug, episode_id).exists() or not episode.get('ad_markers_json'):
        return False
    return not (episode.get('has_transcript') and not db.get_original_segments(slug, episode_id))


def take_recheck_markers(episode_data) -> list | None:
    """The new SponsorBlock markers a re-check left for the next recut, or None."""
    markers = parse_ad_markers((episode_data or {}).get('sb_recut_markers'))
    return markers or None


def finish_recheck(slug, episode_id):
    """Drop the markers the recut has now applied or abandoned."""
    db.update_episode_sponsorblock(slug, episode_id, sb_recut_markers=None)


def release_recheck_markers(slug, episode_id):
    """Abandon unapplied markers and un-see their UUIDs so the next scheduled check retries them."""
    db.release_recheck_markers(slug, episode_id)


def settle_failed_recheck(slug, episode_id, episode_data):
    """A failed re-check recut leaves the episode served as it was: no retry count, no failed status."""
    db.upsert_episode(slug, episode_id, status=(episode_data or {}).get('status') or 'processed',
                      error_message=None, reprocess_mode=None, reprocess_requested_at=None,
                      reprocess_source=None)
    release_recheck_markers(slug, episode_id)
    # complete_job only clears the job; fail_job is reserved for runs that actually failed.
    common._publish_status('complete_job', slug, episode_id)
