"""Download and transcription, including tail and hole re-transcription."""

import logging
import os
from config import (
    log_download_query_enabled,
    UNREVIEWABLE_GAP_SECONDS,
    resolve_tail_retranscribe_tunables,
)

from database.podcasts import has_upstream_audio
from transcriber import CDN_REFUSED_PREFIX
from user_agent import download_user_agent, feed_user_agent
from utils.episode_paths import published_episode_version
from utils.errors import AudioNotReadyError, NoSpeechDetectedError

from utils.http import safe_url_for_log
from utils.log_format import KEEP_URL_QUERY
from utils.language import get_feed_language_override
from utils.text import parse_transcript_segments

from main_app.pipeline import common, passthrough_assets, publish
from main_app.pipeline.shared import (db, storage, transcriber, sponsor_service)

audio_logger = logging.getLogger('podcast.audio')


def _retranscribe_tail_no_vad(slug, episode_id, audio_path, segments,
                              language_override):
    """Re-transcribe the untranscribed episode tail without VAD (spec 1.2).

    Whisper's VAD drops quiet DAI post-rolls, so the transcript can end before
    the audio and no LLM window sees the tail. When the gap is inside the
    configured window, re-run just the tail with vad_filter=False and return the
    segments flagged novad_tail=True. The API backend sends the tail as its own
    upload with `vad_filter=false`; servers without the switch ignore it.
    """
    if not segments:
        return []
    duration = transcriber.get_audio_duration(audio_path)
    if not duration:
        return []
    last_end = segments[-1]['end']
    gap = duration - last_end
    tunables = resolve_tail_retranscribe_tunables(db)
    if gap < tunables['min_seconds'] or gap > tunables['max_seconds']:
        return []

    audio_logger.info(
        f"[{slug}:{episode_id}] Untranscribed tail {gap:.1f}s "
        f"({last_end:.1f}s-{duration:.1f}s); re-transcribing without VAD")
    tail_segments, _reason = transcriber.transcribe_span_no_vad(
        audio_path, last_end, duration, language_override, 'novad_tail')
    return tail_segments or []


def _retranscribe_holes_no_vad(audio_path, segments, language_override, tried=(),
                               *, sparse=False):
    """Re-decode holes the batched decoder skipped. Returns (added segments, empty holes)."""
    if len(segments) < 2:
        return [], []
    hole_min = max(common._setting_float(db, 'vad_gap_mid_min_seconds', 8.0),
                   UNREVIEWABLE_GAP_SECONDS)
    # precise_cut_edges: a long line holding almost no words is re-decoded too.
    return transcriber.repair_gaps(audio_path, segments, hole_min, language_override,
                                   skip=tried, sparse=sparse)


def _repair_transcript(slug, episode_id, audio_path, segments, language_override,
                       tried=(), *, sparse=False):
    """Hole then tail no-VAD repair. Returns (segments, added segments, empty holes)."""
    with common._measure_run_stage('transcription'):
        holes, empty = _retranscribe_holes_no_vad(
            audio_path, segments, language_override, tried, sparse=sparse)
        if holes:
            segments = sorted(segments + holes, key=lambda seg: seg['start'])
        tail = _retranscribe_tail_no_vad(
            slug, episode_id, audio_path, segments, language_override)
    added = holes + tail
    _apply_transcript_corrections(slug, episode_id, added)
    return segments + tail, added, empty


def _apply_transcript_corrections(slug, episode_id, segments):
    """Apply learned sponsor-name transcript corrections to segment text in place."""
    corrected = 0
    for seg in segments:
        original = seg.get('text', '')
        fixed = sponsor_service.apply_transcript_corrections(original)
        if fixed != original:
            seg['text'] = fixed
            corrected += 1
    if corrected:
        audio_logger.info(
            f"[{slug}:{episode_id}] Applied transcript corrections to "
            f"{corrected} segment(s)")


CDN_BLOCKED_MESSAGE = 'CDN blocked the request (403) with both User-Agents'


def _download_episode_audio(episode_url, podcast=None, outcome=None, stream=None):
    """Check CDN availability and download the enclosure. Returns the temp
    audio path; raises on either failure. ``stream`` observes the download."""
    with common._measure_run_stage('download'):
        keep_query = log_download_query_enabled()
        url_for_log = safe_url_for_log(episode_url, keep_path=True, keep_query=keep_query)
        mark = {KEEP_URL_QUERY: keep_query}
        user_agent = download_user_agent(podcast)
        if outcome is not None:
            outcome['download_user_agent'] = user_agent
        available, cdn_error = transcriber.check_audio_availability(episode_url, user_agent=user_agent)
        if not available and cdn_error.startswith(CDN_REFUSED_PREFIX):
            # A 403 may be a permanent User-Agent refusal or a transient block.
            # Probe the alternate configured agent to distinguish them.
            alternate = feed_user_agent(podcast)
            accepted, _ = transcriber.check_audio_availability(episode_url, user_agent=alternate)
            if accepted:
                setting_location = ("Feed settings > Advanced"
                                    if (podcast or {}).get("download_user_agent_override")
                                    else "Settings > Outbound Requests")
                audio_logger.warning(
                    f"Host at {url_for_log} refuses the download User-Agent "
                    f"'{user_agent}' but accepts the feed User-Agent "
                    f"'{alternate}'. Downloading with the feed string. Update the "
                    f"download User-Agent in {setting_location}.", extra=mark)
                available, cdn_error, user_agent = True, None, alternate
                if outcome is not None:
                    outcome['fallback_user_agent'] = alternate
            else:
                cdn_error = CDN_BLOCKED_MESSAGE
        if not available:
            # Without the host the failure is unattributable: the download log
            # line below never runs on this path.
            audio_logger.warning(f"Audio unavailable at {url_for_log}: {cdn_error}", extra=mark)
            raise AudioNotReadyError(cdn_error)
        extra = {'stream': stream} if stream is not None else {}
        audio_path = transcriber.download_audio(episode_url, user_agent=user_agent, **extra)
        if not audio_path:
            raise AudioNotReadyError("Failed to download audio")
        return audio_path


def _resolve_audio_path(slug, episode_id, episode_url, podcast, outcome, preacquired_audio=None):
    """Working audio file: pre-acquired audio, a copy of the retained original, else a fresh download.

    The copy keeps the later retain-move and cleanup-unlink off the retained
    original. Local originals (original_url is a local:// sentinel) are never
    re-downloadable, so a missing one is a hard failure.
    """
    if preacquired_audio:
        return preacquired_audio
    original_path = storage.get_original_path(slug, episode_id)
    if original_path and os.path.exists(original_path):
        audio_logger.info(f"[{slug}:{episode_id}] Reusing retained original audio (skipped download)")
        return common._copy_retained_original_to_temp(original_path)
    if not has_upstream_audio(podcast):
        raise Exception("original audio missing")
    common._publish_status('update_job_stage', slug, episode_id, "downloading", 5)
    audio_logger.info(f"[{slug}:{episode_id}] Downloading audio")
    return _download_episode_audio(episode_url, podcast=podcast, outcome=outcome)


def _next_processed_version(episode_data):
    """Choose a fresh version for published or explicitly requested reruns."""
    previous_version = (episode_data or {}).get('processed_version') or 0
    is_reprocess = (previous_version > 0
                    or bool((episode_data or {}).get('reprocess_requested_at'))
                    or published_episode_version(episode_data) is not None)
    return previous_version + 1 if is_reprocess else 0


def _forced_transcription_already_done(slug, episode_id, requested_at) -> bool:
    """True when an earlier attempt of this same reprocess saved a transcript.

    The forced clear recreates the details row, so a row newer than the request
    holds this request's transcript and a retry after a transient failure may
    reuse it.
    """
    if not requested_at:
        return False
    # Reuse only when the retry will read the same audio file the transcript
    # came from. Without a retained original it re-downloads, and on a DAI
    # feed the fresh file's ad inlays shift, so reused timestamps cut content.
    if not storage.get_original_path(slug, episode_id).exists():
        return False
    transcribed_at = db.get_transcribed_details_created_at(slug, episode_id)
    if transcribed_at and transcribed_at > requested_at:
        audio_logger.info(
            f"[{slug}:{episode_id}] Reusing transcript from an earlier "
            f"attempt of this reprocess (saved {transcribed_at})")
        return True
    return False


def _reuse_stored_publisher_segments(slug, episode_id, segments, audio_path):
    """Stored publisher segments when they fit the audio, else None so the caller refetches."""
    if passthrough_assets.implausible_transcript(segments, audio_path):
        audio_logger.info(f"[{slug}:{episode_id}] Stored publisher transcript does not fit this audio; refetching")
        return None
    return segments


def _download_and_transcribe(slug, episode_id, episode_url,
                              skip_transcription=False, podcast=None,
                              force_transcription=False, outcome=None,
                              preacquired_audio=None, preloaded_segments=None,
                              chapter_trim_skip=False, *, sparse=False,
                              publisher_transcript=False):
    """Pipeline stage: download audio and get/create transcript segments.

    ``skip_transcription``: cue_only preset opt-out; returns (audio_path, [])
    after audio acquisition without transcribing.

    ``force_transcription``: full/reprocess reruns (#692). Transcribes fresh
    instead of reusing the saved transcript; the stale details row is wiped only
    once the fresh transcript exists in memory, so a crash cannot lose both.

    ``podcast``: the caller's already-fetched podcast row (avoids a redundant
    db.get_podcast_by_slug). None is treated as non-local.

    ``outcome``: optional dict; gets ``segments_reused`` True only when saved segments were used.
    ``preacquired_audio``: audio the caller already downloaded (YouTube).
    ``preloaded_segments``: caller-supplied transcript segments (YouTube captions).
    ``chapter_trim_skip``: on a publisher chapter match, skip Whisper and set ``outcome['chapter_trim_markers']``.
    ``sparse``: precise_cut_edges pass-down; the hole repair re-decodes long, near-empty lines too.
    ``publisher_transcript``: skip-detection opt-in; a timed, plausible publisher transcript replaces
    Whisper. ``outcome['upstream_transcript']`` records 'timed' or the fallback reason.

    Returns (audio_path, segments) or raises on failure.
    """
    outcome = {} if outcome is None else outcome
    outcome['segments_reused'] = False
    if skip_transcription:
        original_path = storage.get_original_path(slug, episode_id)
        if preacquired_audio:
            audio_path = preacquired_audio
        elif original_path and os.path.exists(original_path):
            audio_path = common._copy_retained_original_to_temp(original_path)
            audio_logger.info(f"[{slug}:{episode_id}] Reusing retained original audio (skipped download)")
        elif not has_upstream_audio(podcast):
            raise Exception("original audio missing")
        else:
            audio_path = _download_episode_audio(episode_url, podcast=podcast, outcome=outcome)
        audio_logger.info(f"[{slug}:{episode_id}] Transcription skipped (per-feed setting)")
        if force_transcription:
            # The rerun will not write a transcript, so the stale row must
            # go now to keep the pre-existing behavior for this combination.
            db.clear_episode_details(slug, episode_id)
        return audio_path, []

    stored_unusable = False
    upstream_result = None
    try:
        segments = None
        # A publisher transcript cannot stand in for Whisper output.
        episode_row = db.get_episode(slug, episode_id) or {}
        stored_upstream = episode_row.get('transcript_source') == 'upstream'
        current_url = episode_row.get('upstream_transcript_url')
        reuse_upstream = stored_upstream and publisher_transcript and not force_transcription
        if reuse_upstream and not (current_url and current_url == episode_row.get('transcript_source_url')):
            # Stored copy is from another URL, or from before the URL was recorded: fetch fresh.
            audio_logger.info(f"[{slug}:{episode_id}] Stored publisher transcript is not from the current URL; refetching")
            reuse_upstream = False
            force_transcription = True
        if stored_upstream and not publisher_transcript and not force_transcription:
            audio_logger.info(f"[{slug}:{episode_id}] Publisher transcript cannot be reused; transcribing")
            force_transcription = True
        transcript_text = None if force_transcription else storage.get_transcript(slug, episode_id)

        if transcript_text:
            # Prefer the saved whisper segments (with word-level timestamps):
            # parse_transcript_segments drops the word timing that boundary refinement
            # and detection need (#349). Fall back to the text parse if never saved.
            segments = db.get_original_segments(slug, episode_id)
            if segments:
                kind = 'publisher transcript' if reuse_upstream else 'whisper'
                detail = '' if reuse_upstream else ' (word-level)'
                audio_logger.info(f"[{slug}:{episode_id}] Reusing {len(segments)} saved {kind} segments{detail}")
            elif reuse_upstream:
                # An untimed publisher text has no segments to reuse.
                upstream_result = 'untimed'
            else:
                segments = parse_transcript_segments(transcript_text)

        audio_path = None
        if segments:
            # Existing usable transcript: reuse it and skip transcription. A
            # transcript that yields no segments falls through to a fresh
            # transcription below rather than proceeding with nothing.
            outcome['segments_reused'] = True
            duration_min = segments[-1]['end'] / 60
            audio_logger.info(
                f"[{slug}:{episode_id}] Found existing transcript: "
                f"{len(segments)} segments, {duration_min:.1f} min")

            audio_path = _resolve_audio_path(slug, episode_id, episode_url, podcast, outcome, preacquired_audio)
            if reuse_upstream:
                segments = _reuse_stored_publisher_segments(slug, episode_id, segments, audio_path)
                if segments:
                    upstream_result = 'timed'
                    outcome['transcript_source'] = 'upstream'
                else:
                    outcome['segments_reused'] = False
                    stored_unusable = True
            elif preacquired_audio:
                audio_logger.info(f"[{slug}:{episode_id}] Transcript repair skipped (YouTube captions)")
            else:
                language_override = get_feed_language_override(db, slug)
                segments, added, empty_holes = _repair_transcript(
                    slug, episode_id, audio_path, segments, language_override,
                    tried=db.get_repair_holes(slug, episode_id), sparse=sparse)
                db.add_repair_holes(slug, episode_id, empty_holes)
                if added:
                    # A repair adds segments (and may swap a sparse one) of the same transcription, so it
                    # replaces the write-once originals and is not redone next time.
                    repaired_text = transcriber.segments_to_text(segments)
                    storage.save_transcript(slug, episode_id, repaired_text)
                    db.save_repaired_original_transcript(
                        slug, episode_id, repaired_text, segments)
                    audio_logger.info(
                        f"[{slug}:{episode_id}] Stored repaired original transcript "
                        f"(+{len(added)} segments)")
        if not segments:
            audio_path = audio_path or _resolve_audio_path(
                slug, episode_id, episode_url, podcast, outcome, preacquired_audio)

            if chapter_trim_skip:
                markers = publish.pre_cut_chapter_trim_markers(
                    slug, episode_id, audio_path, podcast, outcome,
                    episode_row.get('upstream_chapters_url'))
                if markers:
                    audio_logger.info(
                        f"[{slug}:{episode_id}] Publisher chapter matched the Chapter trim rule "
                        f"({'; '.join(m['reason'] for m in markers)}); transcription and ad detection skipped")
                    outcome['chapter_trim_markers'] = markers
                    if force_transcription or stored_unusable:
                        db.clear_episode_details(slug, episode_id)
                    return audio_path, []
                audio_logger.info(
                    f"[{slug}:{episode_id}] No publisher chapter matched the Chapter trim rule; "
                    f"transcribing as usual")

            publisher_segments = None
            if publisher_transcript and not preloaded_segments:
                # A stored copy found untimed came from this same URL, so it is not fetched again.
                if upstream_result is None:
                    publisher_segments, reason = passthrough_assets.fetch_publisher_segments(
                        slug, episode_id, episode_row, podcast, outcome, audio_path)
                    upstream_result = reason or 'timed'
                if publisher_segments:
                    audio_logger.info(
                        f"[{slug}:{episode_id}] Using the publisher transcript "
                        f"({len(publisher_segments)} segments); Whisper skipped")
                else:
                    audio_logger.info(
                        f"[{slug}:{episode_id}] Publisher transcript not used "
                        f"({upstream_result}); transcribing")

            if publisher_segments:
                segments = publisher_segments
                empty_holes = []
                outcome['transcript_source'] = 'upstream'
            elif preloaded_segments:
                segments = preloaded_segments
                empty_holes = []
                outcome['transcript_source'] = 'youtube_captions'
                _apply_transcript_corrections(slug, episode_id, segments)
                audio_logger.info(
                    f"[{slug}:{episode_id}] Using YouTube captions as the transcript ({len(segments)} segments)")
            else:
                common._publish_status('update_job_stage', slug, episode_id, "pass1:transcribing", 20)
                audio_logger.info(f"[{slug}:{episode_id}] Starting transcription")
                language_override = get_feed_language_override(db, slug)
                with common._measure_run_stage('transcription'):
                    segments = transcriber.transcribe_chunked(
                        audio_path, language_override=language_override,
                    )
                if segments is None:
                    raise Exception("Failed to transcribe audio")
                if not segments:
                    raise NoSpeechDetectedError("No speech detected in audio")

                _apply_transcript_corrections(slug, episode_id, segments)

                duration_min = segments[-1]['end'] / 60
                audio_logger.info(f"[{slug}:{episode_id}] Transcription complete: {len(segments)} segments, {duration_min:.1f} min")

                segments, _added, empty_holes = _repair_transcript(
                    slug, episode_id, audio_path, segments, language_override, sparse=sparse)

            transcript_text = transcriber.segments_to_text(segments)
            if force_transcription or stored_unusable:
                # Wipe the stale row (old transcript, markers, write-once
                # originals) only now that the fresh transcript exists in
                # memory (#692); the saves below recreate it.
                db.clear_episode_details(slug, episode_id)
            storage.save_transcript(slug, episode_id, transcript_text)
            storage.save_original_transcript(slug, episode_id, transcript_text)
            storage.save_original_segments(slug, episode_id, segments)
            db.add_repair_holes(slug, episode_id, empty_holes, replace=True)
            # The one write of the source; a Whisper fallback clears a stale 'upstream' or 'youtube_captions'.
            source = 'upstream' if publisher_segments else 'youtube_captions' if preloaded_segments else None
            db.save_processing_assets(
                slug, episode_id, {'transcript_source': source,
                                   'transcript_source_url': current_url if publisher_segments else None})

        return audio_path, segments
    finally:
        if upstream_result:
            outcome['upstream_transcript'] = upstream_result
