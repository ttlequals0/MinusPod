"""Import the chapters and transcript an upstream feed publishes for a pass-through episode."""

import logging

from config import resolve_tail_retranscribe_tunables
from transcript_differential import OFFSET_TOLERANCE_S, fetch_upstream_transcript
from transcript_generator import TranscriptGenerator
from upstream_chapters import chapters_document, fetch_upstream_chapters
from user_agent import feed_user_agent, settled_download_user_agent

from main_app.pipeline.shared import (db, storage, transcriber)

audio_logger = logging.getLogger('podcast.audio')


def _import_chapters(slug, episode_id, url, user_agent, fallback_user_agent):
    chapters = fetch_upstream_chapters(
        url, user_agent=user_agent, fallback_user_agent=fallback_user_agent)
    if chapters is None:
        audio_logger.warning(f"[{slug}:{episode_id}] Upstream chapters fetch failed; skipping")
        return None
    if not chapters:
        return 0
    storage.save_chapters_json(slug, episode_id, chapters_document(chapters))
    audio_logger.info(f"[{slug}:{episode_id}] Imported {len(chapters)} upstream chapter(s)")
    return len(chapters)


def _timed_segments(cues):
    """Fill a missing cue end with the next cue's start (start + 1.0 for the last)."""
    segments = []
    for i, cue in enumerate(cues):
        seg = dict(cue)
        if seg.get('end') is None:
            seg['end'] = cues[i + 1]['start'] if i + 1 < len(cues) else seg['start'] + 1.0
        segments.append(seg)
    return segments


def _user_agents(outcome, podcast):
    try:
        return settled_download_user_agent(outcome, podcast), feed_user_agent(podcast)
    except Exception:
        return None, None


def fetch_episode_upstream_transcript(episode, outcome, podcast):
    """Fetch and parse the episode's publisher transcript; None on a failed fetch or parse."""
    user_agent, fallback_user_agent = _user_agents(outcome, podcast)
    return fetch_upstream_transcript(
        episode['upstream_transcript_url'], episode.get('upstream_transcript_type'),
        user_agent=user_agent, fallback_user_agent=fallback_user_agent)


def _import_transcript(slug, episode_id, episode, outcome, podcast):
    transcript = fetch_episode_upstream_transcript(episode, outcome, podcast)
    if transcript is None:
        audio_logger.warning(f"[{slug}:{episode_id}] Upstream transcript fetch or parse failed; skipping")
        return 'error'
    if transcript.timed:
        segments = _timed_segments(transcript.cues)
        generator = TranscriptGenerator()
        text = generator.generate_text(segments, [], 0)
        vtt_enabled = db.get_setting('vtt_transcripts_enabled')
        vtt = (generator.generate_vtt(segments, [], 0)
               if vtt_enabled is None or vtt_enabled.lower() == 'true' else None)
    else:
        segments, vtt = None, None
        text = '\n'.join(c['text'] for c in transcript.cues)
    db.save_processing_assets(slug, episode_id, {
        'transcript_text': text, 'transcript_vtt': vtt,
        'original_segments': segments, 'final_segments': segments,
        'transcript_source': 'upstream', 'transcript_source_url': episode.get('upstream_transcript_url'),
        'upstream_transcript': None})
    audio_logger.info(
        f"[{slug}:{episode_id}] Imported {'timed' if transcript.timed else 'untimed'} "
        f"upstream transcript ({len(transcript.cues)} cue(s))")
    return 'timed' if transcript.timed else 'untimed'


def import_upstream_assets(slug, episode_id, episode, podcast=None, outcome=None) -> dict:
    """Store the publisher's chapters and transcript; never raises."""
    episode = episode or {}
    user_agent, fallback_user_agent = _user_agents(outcome, podcast)
    stats = {'upstream_chapters': None, 'upstream_transcript': 'none'}
    chapters_url = episode.get('upstream_chapters_url')
    transcript_url = episode.get('upstream_transcript_url')
    if chapters_url:
        try:
            stats['upstream_chapters'] = _import_chapters(
                slug, episode_id, chapters_url, user_agent, fallback_user_agent)
        except Exception as e:
            audio_logger.warning(f"[{slug}:{episode_id}] Upstream chapters import failed: {e}")
    if transcript_url:
        try:
            stats['upstream_transcript'] = _import_transcript(slug, episode_id, episode, outcome, podcast)
        except Exception as e:
            audio_logger.warning(f"[{slug}:{episode_id}] Upstream transcript import failed: {e}")
            stats['upstream_transcript'] = 'error'
    return stats


def implausible_transcript(segments, audio_path) -> bool:
    """True when a publisher transcript overshoots the audio past the offset tolerance or stops short past the tail threshold."""
    audio_duration = transcriber.get_audio_duration(audio_path)
    if not segments or not audio_duration:
        return True
    last_end = max(seg['end'] for seg in segments)
    return (last_end > audio_duration + OFFSET_TOLERANCE_S
            or audio_duration - last_end > resolve_tail_retranscribe_tunables(db)['min_seconds'])


def fetch_publisher_segments(slug, episode_id, episode, podcast, outcome, audio_path):
    """Timed publisher transcript as segments; (segments, None) on use, else (None, reason)."""
    if not (episode or {}).get('upstream_transcript_url'):
        return None, 'none'
    transcript = fetch_episode_upstream_transcript(episode, outcome, podcast)
    if transcript is None:
        return None, 'fetch_error'
    if not transcript.timed:
        return None, 'untimed'
    segments = _timed_segments(transcript.cues)
    segments.sort(key=lambda seg: (seg['start'], seg['end']))
    if implausible_transcript(segments, audio_path):
        return None, 'implausible'
    return segments, None
