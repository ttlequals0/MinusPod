"""Recut fixtures shared by the hold tests."""
import json

from main_app import processing
from main_app.pipeline import recut
from config import HOLD_REASON_UNCORROBORATED_TAIL


def _held(start=100.0, end=160.0, reason=HOLD_REASON_UNCORROBORATED_TAIL, **extra):
    return {'start': start, 'end': end, 'confidence': 0.9, 'detection_stage': 'claude',
            'held_for_review': True, 'hold_reason': reason, 'was_cut': False,
            'validation': {'decision': 'REVIEW'}, **extra}


STORED_SEGMENTS = [{'start': float(t), 'end': float(t + 5), 'text': 'this episode is sponsored by acme'}
                   for t in range(0, 400, 5)]


def _stored_episode(monkeypatch, markers, confirmed=(), hold_for_review=False):
    monkeypatch.setattr(processing.db, 'get_episode',
                        lambda s, e: {'ad_markers_json': json.dumps(markers), 'podcast_title': 'Example'})
    monkeypatch.setattr(processing.db, 'get_podcast_row', lambda slug: {'id': 42, 'slug': slug, 'hold_for_review': int(hold_for_review)})
    monkeypatch.setattr(processing.db, 'get_podcast_by_slug', lambda slug: {'id': 42, 'slug': slug})
    monkeypatch.setattr(processing.db, 'get_podcast_cue_settings_overrides', lambda pid: {})
    monkeypatch.setattr(processing.db, 'get_episode_corrections', lambda pid, eid: [])
    monkeypatch.setattr(processing.db, 'get_confirmed_corrections', lambda pid, eid: list(confirmed))
    monkeypatch.setattr(processing.db, 'get_false_positive_corrections', lambda pid, eid: [])
    monkeypatch.setattr(processing.db, 'get_episode_audio_analysis', lambda s, e: None)
    monkeypatch.setattr(processing.db, 'get_episode_upstream_transcript', lambda s, e: {})
    monkeypatch.setattr(recut.keep_rules, '_load_stored_dai_differential', lambda s, e: None)


def _build(corrections_confirmed=()):
    return recut._build_recut_ad_list(
        'example-podcast', 'a1b2c3d4e5f6', STORED_SEGMENTS, 600.0, '', 0.80,
        corrections=([], list(corrections_confirmed)))
