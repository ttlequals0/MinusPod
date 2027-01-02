"""Pass 1 ad detection, boundary refinement, validation and confidence gating."""

import json
import logging
from ad_detector import (
    refine_ad_boundaries, snap_early_ads_to_zero, merge_same_sponsor_ads,
    merge_ads_across_short_content_gaps,
    extend_ad_boundaries_by_content,
)

from ad_detector.cue_boundary_snap import snap_ad_boundaries_to_cues
from ad_detector.cue_cut_ads import synthesize_ads_from_cue_matches
from ad_detector.cue_pair_ads import synthesize_ads_from_cue_pairs
from ad_detector.cue_telemetry import build_cue_detection_records
from ad_detector.short_ask_clamp import clamp_short_ask
from ad_detector.silence_boundary_snap import snap_ad_boundaries_to_silence
from audio_analysis.cue_threshold_suggest import near_miss_streak_suggestion
from config import (
    CHAPTER_TRIM_SOURCES, CUE_MATCH_STAGE, DESCRIPTION_CHAPTER_STAGE,
    title_matches_skip_patterns,
    resolve_held_widen_seconds, resolve_max_boundary_shift,
    MIN_CONTENT_BETWEEN_ADS_SECONDS,
    AUDIO_CUE_PAIR_CONFIDENCE, AUDIO_CUE_PAIR_ORIENT_WINDOW_SECONDS,
    AUDIO_CUE_SUGGEST_NEAR_MISS_EPISODES,
    HOLD_REASON_NO_CUE,
    is_cue_backed, resolve_feed_cue_settings,
    resolve_silence_snap_tunables,
    resolve_ad_detection_exclude_start_seconds,
    resolve_max_ad_duration, resolve_hold_for_review,
    resolve_max_ad_duration_confirmed,
    REPEAT_STAGE, REPEAT_MIN_SOURCE_S, REPEAT_MAX_SOURCE_S, REPEAT_MAX_OVERLAP_S,
    is_keep_like, normalize_segment_category,
    VETO_MIN_CUT_SECONDS,
    resolve_splice_veto_enabled,
    CredentialNotConfiguredError,
    ModelNotConfiguredError,
    coerce_bool_setting,
)

from database.settings import registry_get_default
from description_chapters import TO_END, description_trim_spans
from llm_capabilities import (
    PASS_AD_DETECTION_1, clear_fallback,
)

from llm_client import (
    is_auth_error, LimitExceededError,
    ProviderRateLimitedError,
    ProviderRequestRejectedError,
)

from utils.correction_guard import usable_confirmed_corrections
from utils.markers import (finite_number, held_review_window, parse_ad_markers, release_false_positives,
                           user_confirms)
from utils.errors import ServiceUnavailableError
from utils.short_asks import is_clampable_short_ask, unflag
from utils.time import format_duration

from webhook_service import fire_cue_template_quiet_event

from main_app.pipeline import common, cuts
from main_app.pipeline.shared import (db, storage, ad_detector, sponsor_service)

audio_logger = logging.getLogger('podcast.audio')


def _exclude_opening_ads(ads, seconds):
    """Drop markers that begin inside the configured opening window."""
    if seconds <= 0:
        return ads
    return [ad for ad in ads
            if (ad.get('detection_stage') == CUE_MATCH_STAGE and ad.get('category') != 'sponsor')
            or float(ad.get('start', 0)) >= seconds]


def _detect_ads_first_pass(ctx, segments, audio_path,
                            skip_patterns, audio_analysis_result,
                            progress_callback, cancel_event=None,
                            positional_prior_hint="", dai_differential=None,
                            keep_content=None, skip_llm=False,
                            force_create_from_pairs=False,
                            strict_pair_roles=False, episode_duration=0.0,
                            run_stats=None, recurrence_spans=None,
                            action_map=None, transcript_spans=None, loop_runs=None):
    """Pipeline stage: run first-pass ad detection.

    ``keep_content``: None lets the detector resolve the per-feed mode from the
    DB at detection time (the pipeline passes None so a detection_mode toggle
    during the long download/transcription window is honored); True/False
    forces the mode without a DB read.
    ``skip_llm``/``force_create_from_pairs``/``strict_pair_roles``: cue_only
    preset plumbing. ``episode_duration`` backstops the cue-pair fraction guard
    when transcription is skipped.
    ``run_stats``: stamped with detection_degraded when pass 1 fails but
    publishes on pattern/cross-fetch markers alone.
    ``recurrence_spans``: optional cross-episode text-recurrence spans, rendered
    per window, pass-1 only.
    ``action_map``: the run's resolved category actions, shared with detection.
    ``transcript_spans``: upstream transcript gaps for detector stage 2.6.
    ``loop_runs``: the run's Whisper repetition runs, found once by the caller.

    Returns (first_pass_ads, first_pass_count, ad_result).
    """
    slug = ctx.slug
    episode_id = ctx.episode_id
    common._publish_status('update_job_stage', slug, episode_id, "pass1:detecting", 50)
    clear_fallback(episode_id, PASS_AD_DETECTION_1)

    ad_result = ad_detector.process_transcript(
        segments,
        audio_path=audio_path,
        skip_patterns=skip_patterns,
        progress_callback=progress_callback,
        audio_analysis=audio_analysis_result,
        dai_differential=dai_differential,
        cancel_event=cancel_event,
        ctx=ctx,
        positional_prior_hint=positional_prior_hint,
        recurrence_spans=recurrence_spans,
        keep_content=keep_content,
        skip_llm=skip_llm,
        action_map=action_map,
        transcript_spans=transcript_spans,
        loop_runs=loop_runs,
    )
    storage.save_ads_json(slug, episode_id, ad_result, pass_number=1)

    ad_detection_status = ad_result.get('status', 'success')
    first_pass_ads = ad_result.get('ads', [])

    if ad_detection_status == 'failed':
        error_msg = ad_result.get('error', 'Unknown error')
        audio_logger.error(f"[{slug}:{episode_id}] Ad detection failed: {error_msg}")
        # Each typed re-raise below marks the stage failed first; the type is
        # what _handle_processing_failure routes on.
        typed = None
        if ad_result.get('rate_limited_hold'):
            # Held 429 (#696): defers the episode and pauses the queue until
            # the provider's reset.
            typed = ProviderRateLimitedError(
                f"Ad detection failed: {error_msg}",
                retry_after_seconds=float(ad_result.get('retry_after_seconds') or 0),
                provider_key=ad_result.get('provider_key'),
                credential_slot=ad_result.get('credential_slot'),
                manual=ad_result.get('manual', False),
                phase='detection',
            )
        elif ad_result.get('connectivity'):
            # Endpoint unreachable rather than a bad response, so the offline
            # queue (#482) can defer instead of failing the episode.
            typed = ServiceUnavailableError('llm', f"Ad detection failed: {error_msg}")
        elif ad_result.get('limit_exceeded'):
            # Terminal limit error, not the stringified 429 text that
            # re-classifies as transient (#491).
            typed = LimitExceededError(f"Ad detection failed: {error_msg}")
        elif ad_result.get('credential_not_configured'):
            typed = CredentialNotConfiguredError()
        elif ad_result.get('auth_error'):
            # Rejected credential: auth_cause makes is_auth_error recognize this
            # untyped wrapper, so the handler keeps the retry budget.
            typed = Exception(f"Ad detection failed: {error_msg}")
            typed.auth_cause = True
        elif ad_result.get('model_not_configured'):
            # A bare Exception would default to transient and burn the retry
            # ladder. error_msg is already the exact resolver message.
            typed = ModelNotConfiguredError('claude_model', error_msg)
        elif ad_result.get('provider_rejected'):
            typed = ProviderRequestRejectedError(
                f"Ad detection failed: {error_msg}",
                status_code=ad_result.get('last_error_status'),
            )
        if typed is not None:
            db.upsert_episode(slug, episode_id, ad_detection_status='failed')
            raise typed
        # Degraded continue: a transient, non-auth failure that still left
        # pattern/cross-fetch markers publishes those instead of failing.
        # Auth-class failures and zero markers still raise. A partial window
        # failure is excluded (a retry will likely complete, and pattern-only cuts
        # would discard the successful windows' markers); only a total outage degrades.
        windows_total = ad_result.get('windows_total') or 0
        windows_failed = ad_result.get('windows_failed') or 0
        # A pass stopped early never saw most of the episode, so it is never a total outage.
        partial_window_failure = (bool(ad_result.get('stopped_early'))
                                  or 0 < windows_failed < windows_total)
        classification_error = Exception(error_msg)
        if (first_pass_ads and not partial_window_failure
                and common.is_transient_error(classification_error)
                and not is_auth_error(classification_error)):
            sanitized = ' '.join(error_msg.split())[:300]
            audio_logger.warning(
                f"[{slug}:{episode_id}] Ad detection degraded: publishing "
                f"{len(first_pass_ads)} pattern/cross-fetch marker(s) ({sanitized})")
            db.upsert_episode(slug, episode_id, ad_detection_status='failed',
                              detection_degraded=sanitized)
            if run_stats is not None:
                run_stats['detection_degraded'] = sanitized
            return first_pass_ads, len(first_pass_ads), ad_result
        db.upsert_episode(slug, episode_id, ad_detection_status='failed')
        raise Exception(f"Ad detection failed: {error_msg}")

    db.upsert_episode(slug, episode_id, ad_detection_status='success')

    if first_pass_ads:
        total_ad_time = sum(ad['end'] - ad['start'] for ad in first_pass_ads)
        audio_logger.info(f"[{slug}:{episode_id}] First pass: Detected {len(first_pass_ads)} ads ({total_ad_time/60:.1f} min)")
    else:
        audio_logger.info(f"[{slug}:{episode_id}] First pass: No ads detected")

    # Resolve per-feed cue knobs (one DB read; falls back to global then default).
    podcast_id = ctx.podcast_id
    cue_settings = resolve_feed_cue_settings(db, podcast_id)
    snap_confidence = cue_settings['snap_confidence']
    snap_lead = cue_settings['snap_lead']
    snap_lag = cue_settings['snap_lag']
    allow_transition = cue_settings['transition_snap_enabled']

    # Cue-pair ad synthesis (opt-in): when the LLM missed a break bracketed by two
    # high-confidence cues, synthesize an ad spanning the pair. Off by default
    # because it breaks the "cue is supporting evidence only" contract
    # (audio_cue_create_from_pairs); the reviewer still evaluates every one (#350).
    cue_pair_skip_diagnostics = {}
    if audio_analysis_result and (cue_settings['create_from_pairs'] or force_create_from_pairs):
        try:
            updated, cue_pair_skip_diagnostics = synthesize_ads_from_cue_pairs(
                first_pass_ads, audio_analysis_result,
                min_confidence=db.get_setting_float('audio_cue_pair_confidence', AUDIO_CUE_PAIR_CONFIDENCE),
                min_break_s=cue_settings['pair_min_break'],
                max_break_s=cue_settings['pair_max_break'],
                total_duration=(episode_duration if episode_duration > 0
                                else segments[-1]['end'] if segments else 0.0),
                max_break_fraction=cue_settings['pair_max_break_fraction'],
                orient_window_s=db.get_setting_float('audio_cue_pair_orient_window_seconds', AUDIO_CUE_PAIR_ORIENT_WINDOW_SECONDS),
                strict_roles=strict_pair_roles,
            )
            added = len(updated) - len(first_pass_ads)
            if added:
                audio_logger.info(
                    f"[{slug}:{episode_id}] Cue pair: synthesised {added} ad(s) "
                    f"from unmatched cue pairs"
                )
            first_pass_ads = updated
        except Exception as e:
            audio_logger.warning(
                f"[{slug}:{episode_id}] Cue pair synthesis skipped: {e}"
            )

    # Cue cut: templates that cut their own matches become markers, with or without pairs (#874).
    # The pair confidence knob doubles as the cut confidence floor.
    cue_cut_skip_diagnostics = {}
    if audio_analysis_result:
        try:
            updated, cue_cut_skip_diagnostics = synthesize_ads_from_cue_matches(
                first_pass_ads, audio_analysis_result,
                cue_settings.get('cut_matches', False),
                min_confidence=db.get_setting_float('audio_cue_pair_confidence', AUDIO_CUE_PAIR_CONFIDENCE),
            )
            added = len(updated) - len(first_pass_ads)
            if added:
                audio_logger.info(
                    f"[{slug}:{episode_id}] Cue cut: {added} marker(s) from matched cues")
            first_pass_ads = updated
        except Exception as e:
            audio_logger.warning(
                f"[{slug}:{episode_id}] Cue cut skipped: {e}"
            )

    # Snap both ad edges to nearby audio cues, capped by the reviewer's
    # max_boundary_shift so a misfiring cue cannot warp a boundary past what the
    # user authorised. A no-op without audio_cue signals (#350).
    # Edge snapshot before snap, for telemetry edge distances.
    pre_snap_ads = ([{'start': a.get('start'), 'end': a.get('end')} for a in first_pass_ads]
                    if audio_analysis_result else [])
    if first_pass_ads and audio_analysis_result:
        try:
            max_shift = resolve_max_boundary_shift(db)
            # A kept marker stays where the LLM put it: snapping would make
            # it swallow a break cue that a later cut needs.
            snappable = [ad for ad in first_pass_ads if not is_keep_like(
                (action_map or {}).get(normalize_segment_category(ad.get('category'))))]
            # Mutates the markers in place (edges + cue_snap metadata).
            snap_ad_boundaries_to_cues(
                snappable, audio_analysis_result, max_shift,
                min_confidence=snap_confidence,
                snap_lead_s=snap_lead,
                snap_lag_s=snap_lag,
                allow_transition=allow_transition,
            )
        except Exception as e:
            audio_logger.warning(
                f"[{slug}:{episode_id}] Cue boundary snap skipped: {e}"
            )

    # Snap ad edges to nearby silence spans (per-feed opt-in, Phase B task B3).
    # Duration-only by design; ignores compute_applied_cuts trust exceptions.
    silence_spans = audio_analysis_result.silence_spans if audio_analysis_result else []
    if first_pass_ads and silence_spans:
        try:
            # Use tunables the analyzer already resolved; fall back only when
            # audio_analysis_result is absent (defensive, not a normal path).
            cached = getattr(audio_analysis_result, 'silence_tunables', None)
            silence_tunables = cached if cached is not None else resolve_silence_snap_tunables(db)
            snap_ad_boundaries_to_silence(
                first_pass_ads, silence_spans,
                max_distance_s=silence_tunables['max_distance_seconds'],
                min_silence_s=silence_tunables['min_duration_seconds'],
            )
        except Exception as e:
            audio_logger.warning(
                f"[{slug}:{episode_id}] Silence boundary snap skipped: {e}"
            )

    # Record per-cue detection telemetry (advisory only; measures pre-snap edges so distances reflect original LLM boundaries).
    if audio_analysis_result and podcast_id:
        try:
            records = build_cue_detection_records(
                first_pass_ads, audio_analysis_result,
                pre_snap_ads=pre_snap_ads,
                pair_skip_diagnostics={**cue_pair_skip_diagnostics, **cue_cut_skip_diagnostics},
                snap_confidence=snap_confidence,
                snap_lead_s=snap_lead,
                snap_lag_s=snap_lag,
            )
            db.record_cue_detections(podcast_id, episode_id, records)
        except Exception as e:
            audio_logger.warning(
                f"[{slug}:{episode_id}] Cue detection telemetry skipped: {e}"
            )

    return first_pass_ads, len(first_pass_ads), ad_result


def _suggest_cue_thresholds(slug, episode_id, podcast_id, audio_analysis_result):
    """Warn when a template keeps missing by a hair, naming the threshold that would
    work. Returns {template_id: suggested}; advisory, nothing is applied."""
    silent = [tpl for tpl in
              getattr(audio_analysis_result, 'cue_templates_debug', None) or []
              if not tpl.get('match_count')]
    if not silent:
        return {}
    try:
        peaks = db.cue_template_episode_peaks(
            podcast_id, [tpl['id'] for tpl in silent],
            AUDIO_CUE_SUGGEST_NEAR_MISS_EPISODES)
    except Exception as e:
        audio_logger.warning(
            f"[{slug}:{episode_id}] Cue threshold suggestion skipped: {e}")
        return {}
    suggestions = {}
    for tpl in silent:
        episode_peaks = peaks.get(tpl['id']) or []
        suggested = near_miss_streak_suggestion(
            tpl.get('eff_threshold'), episode_peaks)
        if suggested is None:
            continue
        suggestions[tpl['id']] = suggested
        scores = ", ".join(
            f"{best:.3f}"
            for best, _ in episode_peaks[:AUDIO_CUE_SUGGEST_NEAR_MISS_EPISODES])
        audio_logger.warning(
            f"[{slug}:{episode_id}] Cue template {tpl['id']} ({tpl.get('label')!r}) "
            f"peaked at {scores} across the last "
            f"{AUDIO_CUE_SUGGEST_NEAR_MISS_EPISODES} episodes without ever "
            f"clearing its {tpl['eff_threshold']:.3f} threshold; a threshold of "
            f"{suggested:.2f} would have matched all of them")
    return suggestions


def _window_stats(total, failed, losses=None):
    """Per-pass window coverage, plus what the lost windows were lost to."""
    stats = {'total': total, 'failed': failed or 0}
    if losses:
        stats['failureClasses'] = dict(losses)
    return stats


def _quiet_templates_to_notify(activity, enabled_template_ids):
    """Quiet cue-template activity rows whose template is currently enabled."""
    return [a for a in activity if a['quiet'] and a['templateId'] in enabled_template_ids]


def _notify_quiet_cue_templates(slug, podcast_name, podcast_id, cue_templates,
                                threshold_suggestions=None):
    """Fire Cue Template Quiet for each enabled template gone quiet on this feed.

    ``threshold_suggestions`` maps template id to the threshold its near-miss
    streak needed, so the alert says what to change. Best-effort (#599): a
    notification failure must not break the run.
    """
    try:
        activity = db.cue_template_recent_activity(podcast_id)
        templates = {t['id']: t for t in cue_templates}
        enabled_ids = {tid for tid, t in templates.items() if t.get('enabled')}
        for a in _quiet_templates_to_notify(activity, enabled_ids):
            fire_cue_template_quiet_event(
                slug, podcast_name, a['templateId'],
                templates.get(a['templateId'], {}).get('label'), a['lastMatchAt'],
                suggested_threshold=(threshold_suggestions or {}).get(
                    a['templateId']))
    except Exception as e:
        audio_logger.warning(f"[{slug}] Cue template quiet check skipped: {e}")


def _vad_gap_enabled(db) -> bool:
    """Read the vad_gap_detection_enabled setting (default True)."""
    value = db.get_setting('vad_gap_detection_enabled')
    if value is None:
        return True
    return str(value).strip().lower() != 'false'


def _vad_gap_cut_speechless_adjacent(db, slug) -> bool:
    """Effective cut-speech-free-gaps setting for a feed (per-feed override, else global)."""
    if db is None:
        return False
    return db.resolve_vad_gap_cut_speechless_adjacent(slug)


def _clamp_short_asks(ads, segments, masters=None):
    """Snap flagged short asks to sentence edges within the edge cap, in place; others untouched.
    Sweeps rebuild cut dicts, so ``masters`` get the result too, or the render would not find them cut."""
    for ad in ads:
        if ad.get('short_ask') is not True:
            continue
        master = cuts._find_master(masters, ad) if masters else None
        # A merge that outgrew the length cap is no short ask; clamping it would cut it back to the origin.
        if is_clampable_short_ask(ad):
            clamp_short_ask(ad, segments)
        else:
            unflag(ad)
        if master is None or master is ad:
            continue
        master['start'], master['end'] = ad['start'], ad['end']
        for key in ('short_ask', 'short_ask_origin'):
            if key not in ad:
                master.pop(key, None)
    return ads


def _refine_boundaries(all_ads, segments, db=None, false_positive_corrections=None,
                       podcast_name=None, keep_ads=None):
    """Apply the boundary refinement pipeline. Returns updated list.

    ``false_positive_corrections`` reach the filler-gap merge so it never
    collapses a span the user rejected (merging would dilute the validator's
    overlap ratio). ``podcast_name`` keeps the host's own site out of harvested
    sponsor tokens. ``keep_ads`` (partitioned out of ``all_ads`` upstream) are
    barriers for the edge refinement, the content extension, the early snap to
    0:00 and both merges: no step here grows a marker into or across one. The
    repeat-twin search passes every known marker here, so twins neither grow into
    nor merge across any of them.
    """
    if all_ads and segments:
        all_ads = refine_ad_boundaries(all_ads, segments, barriers=keep_ads)
    if all_ads and segments:
        all_ads = extend_ad_boundaries_by_content(all_ads, segments,
                                                  podcast_name=podcast_name,
                                                  barriers=all_ads + list(keep_ads or []))
    if all_ads:
        all_ads = snap_early_ads_to_zero(all_ads, barriers=keep_ads)
    min_content = common._setting_float(db, 'min_content_between_ads_seconds',
                                 MIN_CONTENT_BETWEEN_ADS_SECONDS,
                                 allow_zero=True) if db else MIN_CONTENT_BETWEEN_ADS_SECONDS
    if all_ads and segments:
        # Same threshold as the filler-gap pass below: one operator setting
        # decides how much speech makes a gap real show content.
        all_ads = merge_same_sponsor_ads(all_ads, segments,
                                         podcast_name=podcast_name,
                                         min_content_seconds=min_content,
                                         barriers=keep_ads)
    if all_ads:
        all_ads = merge_ads_across_short_content_gaps(
            all_ads, segments or [],
            min_content_seconds=min_content,
            false_positive_corrections=false_positive_corrections,
            barriers=keep_ads,
        )
    return _clamp_short_asks(all_ads, segments) if all_ads else all_ads


def _apply_heuristic_rolls(slug, episode_id, all_ads, segments, podcast_name,
                            episode_duration, skip_patterns, db, audio_analysis=None,
                            keep_ads=None):
    """Append heuristic pre/post-roll and VAD-gap ads to ``all_ads`` in place.

    A roll or VAD gap marker that would cover ``keep_ads`` is not emitted, and a VAD
    adjacency extension stops at them; only the held review marker for an oversized
    adjacent gap may still span one (see ``detect_vad_gaps``).
    """
    if not segments:
        return
    from roll_detector import detect_preroll, detect_postroll
    preroll_ad = detect_preroll(segments, all_ads, podcast_name=podcast_name,
                                skip_patterns=skip_patterns, kept_spans=keep_ads)
    if preroll_ad:
        all_ads.append(preroll_ad)
        audio_logger.info(f"[{slug}:{episode_id}] Heuristic pre-roll: 0.0s-{preroll_ad['end']:.1f}s")

    postroll_ad = detect_postroll(segments, all_ads, episode_duration=episode_duration,
                                  skip_patterns=skip_patterns, kept_spans=keep_ads)
    if postroll_ad:
        all_ads.append(postroll_ad)
        audio_logger.info(f"[{slug}:{episode_id}] Heuristic post-roll: {postroll_ad['start']:.1f}s-{postroll_ad['end']:.1f}s")

    # VAD-gap detection (head/mid/tail)
    if _vad_gap_enabled(db):
        from vad_gap_detector import confident_show_cue_spans, detect_vad_gaps, show_cue_spans
        vad_gap_ads = detect_vad_gaps(
            segments, all_ads, episode_duration,
            start_min_seconds=common._setting_float(db, 'vad_gap_start_min_seconds', 3.0),
            mid_min_seconds=common._setting_float(db, 'vad_gap_mid_min_seconds', 8.0),
            tail_min_seconds=common._setting_float(db, 'vad_gap_tail_min_seconds', 3.0),
            show_cues=show_cue_spans(audio_analysis),
            label=f"{slug}:{episode_id}",
            confident_cues=confident_show_cue_spans(audio_analysis),
            kept_spans=keep_ads,
            repair_holes=db.get_repair_holes(slug, episode_id) if db is not None else None,
            cut_speechless_adjacent=_vad_gap_cut_speechless_adjacent(db, slug),
        )
        if vad_gap_ads:
            all_ads.extend(vad_gap_ads)
            audio_logger.info(
                f"[{slug}:{episode_id}] VAD gap detector: {len(vad_gap_ads)} gap(s) marked"
            )


def _usable_confirmed(slug, episode_id, db, confirmed, false_positive_spans,
                      episode=None):
    """Confirmed corrections minus legacy ones (under 1 s, superseded, or outside a widened held window)."""
    if not confirmed:
        return confirmed
    if episode is None:
        episode = db.get_episode(slug, episode_id) or {}
    markers = parse_ad_markers(episode.get('ad_markers_json')) or []
    widen_s = resolve_held_widen_seconds(db)
    cap = resolve_max_boundary_shift(db)
    window_for = None if widen_s <= 0 else (
        lambda m: held_review_window(episode, markers, m, false_positive_spans, widen_s, cap))
    return usable_confirmed_corrections(
        confirmed, markers, window_for, label=f"[{slug}:{episode_id}] ")


def _load_user_corrections(slug, episode_id, db, episode=None):
    """Load FP and confirmed corrections for the episode and log counts."""
    podcast = db.get_podcast_row(slug)
    podcast_id = podcast['id'] if podcast else None
    false_positive_corrections = db.get_false_positive_corrections(
        podcast_id, episode_id) if podcast_id is not None else []
    if false_positive_corrections:
        audio_logger.info(f"[{slug}:{episode_id}] Loaded {len(false_positive_corrections)} false positive corrections")

    confirmed_corrections = db.get_confirmed_corrections(
        podcast_id, episode_id) if podcast_id is not None else []
    confirmed_corrections = _usable_confirmed(
        slug, episode_id, db, confirmed_corrections, false_positive_corrections,
        episode=episode)
    false_positive_corrections = release_false_positives(false_positive_corrections, confirmed_corrections)
    if confirmed_corrections:
        audio_logger.info(f"[{slug}:{episode_id}] Loaded {len(confirmed_corrections)} confirmed corrections")

    return false_positive_corrections, confirmed_corrections


def _without_auto_filed(corrections):
    """Corrections with pass-2 auto-filed confirms dropped: a detection run takes no span or skip from them."""
    false_positives, confirmed = corrections
    return false_positives, user_confirms(confirmed)


def _gate_validation_by_confidence(slug, episode_id, validation_ads, min_cut_confidence,
                                    cue_gate_enabled=False):
    """Apply ACCEPT/REJECT/REVIEW confidence gating. Returns (ads_to_remove, low_confidence_count)."""
    ads_to_remove = []
    low_confidence_count = 0
    for ad in validation_ads:
        validation = ad.get('validation', {})
        decision = validation.get('decision')
        if decision == 'REJECT':
            ad['was_cut'] = False
            continue
        if decision == 'ACCEPT':
            ad['was_cut'] = True
            ads_to_remove.append(ad)
            continue
        # Held ads are high-confidence REVIEWs; they must never be cut.
        if ad.get('held_for_review'):
            ad['was_cut'] = False
            audio_logger.info(
                f"[{slug}:{episode_id}] Holding ad for review "
                f"({ad.get('hold_reason', 'unknown')}): "
                f"{ad['start']:.1f}s-{ad['end']:.1f}s"
            )
            continue
        confidence = validation.get('adjusted_confidence', ad.get('confidence', 1.0))
        if confidence < min_cut_confidence:
            low_confidence_count += 1
            ad['was_cut'] = False
            audio_logger.info(
                f"[{slug}:{episode_id}] Keeping REVIEW ad in audio: "
                f"{ad['start']:.1f}s-{ad['end']:.1f}s ({confidence:.0%} < {min_cut_confidence:.0%})"
            )
            continue
        # REVIEW fall-through guard: the validator's rounding keeps a REVIEW ad
        # below threshold, so this is belt-and-suspenders for one at/above it (e.g.
        # non-validator inputs): on a cue-gated feed hold it if it has no cue.
        if cue_gate_enabled and not is_cue_backed(ad):
            ad['was_cut'] = False
            ad['held_for_review'] = True
            ad['hold_reason'] = HOLD_REASON_NO_CUE
            audio_logger.info(
                f"[{slug}:{episode_id}] Holding REVIEW ad (no cue evidence): "
                f"{ad['start']:.1f}s-{ad['end']:.1f}s"
            )
            continue
        ad['was_cut'] = True
        ads_to_remove.append(ad)
    return ads_to_remove, low_confidence_count


def _cue_snap_settings(podcast_id):
    """The feed's detection cue snap knobs, as snap_split_edge keywords."""
    cue_settings = resolve_feed_cue_settings(db, podcast_id)
    return {
        'max_boundary_shift_s': resolve_max_boundary_shift(db),
        'snap_lead_s': cue_settings['snap_lead'],
        'snap_lag_s': cue_settings['snap_lag'],
        'min_confidence': cue_settings['snap_confidence'],
    }


def _build_validator(episode_duration, segments, episode_description, *,
                     false_positive_corrections, min_cut_confidence,
                     max_ad_duration_override, cue_gate_enabled,
                     confirmed_corrections=None, positional_prior=None,
                     splice_veto=True, podcast_id=None, podcast_name=None,
                     cue_only_safety=None, cue_unproven_template_ids=None,
                     transcript_spans=None, loop_runs=None, kept_spans=None,
                     hold_for_review):
    """Single construction point for AdValidator; owns the splice-veto settings reads.

    - pass 1 passes positional_prior (original-timeline zones);
    - pass 2 sets splice_veto=False (no audio analysis, so the veto could never
      corroborate a splice) and omits positional_prior/confirmed_corrections
      (processed-audio coordinates);
    - recut passes everything except positional_prior.
    ``kept_spans`` are spans no merge or extension may cover: the keep-partitioned markers, and in
    pass 2 every hard-protected range.
    """
    from ad_validator import AdValidator
    max_ad_duration = resolve_max_ad_duration(db, podcast_id)
    # Same knobs as the detection snap, for the edges an estimated-span split creates.
    cue_snap_settings = _cue_snap_settings(podcast_id)
    max_ad_duration_confirmed = resolve_max_ad_duration_confirmed(db)
    splice_kwargs = {}
    if splice_veto:
        splice_kwargs = {
            'splice_veto_enabled': resolve_splice_veto_enabled(
                db, podcast_id,
                db.get_setting_bool('splice_veto_enabled', default=coerce_bool_setting(
                    registry_get_default('splice_veto_enabled')))),
            'veto_min_cut_seconds': db.get_setting_float('veto_min_cut_seconds',
                                                         VETO_MIN_CUT_SECONDS),
        }
    return AdValidator(
        episode_duration, segments, episode_description,
        false_positive_corrections=false_positive_corrections,
        confirmed_corrections=confirmed_corrections,
        min_cut_confidence=min_cut_confidence,
        positional_prior=positional_prior,
        max_ad_duration_override=max_ad_duration_override,
        cue_gate_enabled=cue_gate_enabled,
        differential_corr_max=db.get_setting_float(
            'differential_measured_corr_max',
            registry_get_default('differential_measured_corr_max')),
        sponsor_service=sponsor_service,
        max_ad_duration=max_ad_duration,
        max_ad_duration_confirmed=max_ad_duration_confirmed,
        cue_only_safety=cue_only_safety,
        cue_unproven_template_ids=cue_unproven_template_ids,
        podcast_name=podcast_name,
        transcript_spans=transcript_spans,
        loop_runs=loop_runs,
        kept_spans=kept_spans,
        cue_snap_settings=cue_snap_settings,
        opening_excluded=resolve_ad_detection_exclude_start_seconds(db, podcast_id) > 0,
        hold_for_review=hold_for_review,
        **splice_kwargs,
    )


def _description_chapter_markers(description, episode_duration, description_trim):
    """Build the always-cut markers for the feed's description chapter rule."""
    pattern, mode = description_trim or (None, None)
    return [{'start': start, 'end': end, 'category': 'outro', 'confidence': 1.0,
             'detection_stage': DESCRIPTION_CHAPTER_STAGE, 'sponsor': None,
             'reason': f'Description chapter: {title}'}
            for start, end, title in description_trim_spans(
                description, pattern, mode, episode_duration)]


def reconcile_description_chapter(all_ads, description, episode_duration, description_trim):
    """Re-sync stored trim markers to the feed's rule: re-derive description ones, keep chapter ones that still match (re-ended on a mode change)."""
    pattern, mode = description_trim or (None, None)
    mode = mode or TO_END
    patterns_json = json.dumps([pattern]) if pattern else None

    def chapter_matches(ad):
        title = (ad.get('reason') or '').removeprefix('Chapter: ')
        return patterns_json is not None and title_matches_skip_patterns(title, patterns_json)

    def moded(ad):
        if ad.get('trim_mode', mode) == mode:
            return ad
        end = episode_duration if mode == TO_END and episode_duration else ad['end']
        return {**ad, 'end': end, 'trim_mode': mode}

    chapter_ads = [ad for ad in all_ads
                   if ad.get('detection_stage') == DESCRIPTION_CHAPTER_STAGE
                   and ad.get('source') in CHAPTER_TRIM_SOURCES]
    desc_ads = [ad for ad in all_ads
                if ad.get('detection_stage') == DESCRIPTION_CHAPTER_STAGE
                and ad.get('source') not in CHAPTER_TRIM_SOURCES]
    fresh = _description_chapter_markers(description, episode_duration, description_trim)
    fresh_keys = {(ad['start'], ad['end']) for ad in fresh}
    stored_keys = {(ad['start'], ad['end']) for ad in desc_ads}
    stale = [ad for ad in desc_ads if (ad['start'], ad['end']) not in fresh_keys]
    added = [ad for ad in fresh if (ad['start'], ad['end']) not in stored_keys]
    matching = [ad for ad in chapter_ads if chapter_matches(ad)]
    if mode == TO_END:
        matching = sorted(matching, key=lambda ad: ad['start'])[:1]
    survivors = [(ad, moded(ad)) for ad in matching]
    if (not added and not stale and len(survivors) == len(chapter_ads)
            and all(old is new for old, new in survivors)):
        return all_ads
    others = [ad for ad in all_ads if ad not in desc_ads and ad not in chapter_ads]
    kept = [ad for ad in desc_ads if ad not in stale]
    result = [*others, *kept, *(new for _old, new in survivors), *added]
    return sorted(result, key=lambda ad: ad['start'])


def _dai_spot_spans(audio_analysis):
    """(start, end) of each cross-fetch differential region; the fetcher cuts them at silences, so one per spot."""
    regions = ((audio_analysis or {}).get('dai_differential') or {}).get('regions') or []
    spans = []
    for region in regions:
        if not isinstance(region, dict) or region.get('kind') != 'differential':
            continue
        lo, hi = finite_number(region.get('start_s')), finite_number(region.get('end_s'))
        if lo is not None and hi is not None and hi > lo:
            spans.append((lo, hi))
    return spans


def _repeat_sources(ads_to_remove, segment_actions, spot_spans):
    """[(span, marker)] to search for: each cut marker, and each measured spot inside one."""
    # A repeated spot never reproduces REPEAT_MIN_COVERAGE of its whole merged break, so spots are searched alone.
    def searchable(lo, hi):
        return REPEAT_MIN_SOURCE_S <= hi - lo <= REPEAT_MAX_SOURCE_S

    sources = []
    for ad in ads_to_remove:
        if ad.get('held_for_review') or is_keep_like(
                (segment_actions or {}).get(normalize_segment_category(ad.get('category')))):
            continue
        start, end = ad['start'], ad['end']
        if searchable(start, end):
            sources.append(((start, end), ad))
        for lo, hi in spot_spans:
            # A spot that straddles the cut edge reaches audio nobody judged to be an ad
            if lo < start - REPEAT_MAX_OVERLAP_S or hi > end + REPEAT_MAX_OVERLAP_S:
                continue
            lo, hi = max(lo, start), min(hi, end)
            whole = abs(lo - start) <= REPEAT_MAX_OVERLAP_S and abs(hi - end) <= REPEAT_MAX_OVERLAP_S
            if not whole and searchable(lo, hi):
                sources.append(((lo, hi), ad))
    return sources


def _find_episode_repeats(slug, episode_id, ads_to_remove, known_ads, audio_path, episode_duration,
                          segment_actions, *, spot_spans=()):
    """Unvalidated markers for other copies of the spots about to be cut; never raises."""
    sources = _repeat_sources(ads_to_remove, segment_actions, spot_spans)
    if not sources or not audio_path:
        return []
    spans = [span for span, _ad in sources]
    blocked = spans + [(ad['start'], ad['end']) for _span, ad in sources] + [
        (ad['start'], ad['end']) for ad in known_ads]
    try:
        found = ad_detector.audio_fingerprinter.find_in_episode_repeats(
            audio_path, spans, blocked, episode_duration)
    except Exception as e:
        audio_logger.warning(f"[{slug}:{episode_id}] In-episode repeat search skipped: {e}")
        return []
    twins = []
    for index, match in found:
        (src_start, src_end), source = sources[index]
        twin = {
            'start': match.start, 'end': match.end, 'confidence': match.similarity,
            'reason': (f"Repeats the ad at {format_duration(src_start)} "
                       f"(audio similarity {match.similarity:.2f}, coverage {match.coverage:.2f})"),
            'sponsor': source.get('sponsor'), 'detection_stage': REPEAT_STAGE,
        }
        if source.get('category'):
            twin['category'] = source['category']
        twins.append(twin)
        audio_logger.info(
            f"[{slug}:{episode_id}] Ad at {src_start:.1f}s-{src_end:.1f}s repeats at "
            f"{match.start:.1f}s-{match.end:.1f}s (similarity {match.similarity:.2f}, "
            f"coverage {match.coverage:.2f})")
    return twins


def _validate_repeat_twins(slug, episode_id, validator, ads_to_remove, validated_ads, keep_ads, segments,
                           audio_path, episode_duration, segment_actions, min_cut_confidence, *, db,
                           false_positive_corrections, podcast_name, audio_analysis, cue_gate_enabled):
    """Find, refine, validate and gate in-episode repeats; (cuts, validated twins, low_confidence, rejected)."""
    known_ads = [*validated_ads, *(keep_ads or [])]
    twins = _find_episode_repeats(
        slug, episode_id, ads_to_remove, known_ads, audio_path, episode_duration, segment_actions,
        spot_spans=_dai_spot_spans(audio_analysis))
    if not twins:
        return [], [], 0, 0
    # Same edge refinement as other markers; known_ads act as barriers so a twin stays out of them.
    twins = _refine_boundaries(
        twins, segments, db=db, false_positive_corrections=false_positive_corrections,
        podcast_name=podcast_name, keep_ads=known_ads)
    twin_result = validator.validate(twins, audio_analysis=audio_analysis, actions_map=segment_actions)
    twin_cuts, twin_low_confidence = _gate_validation_by_confidence(
        slug, episode_id, twin_result.ads, min_cut_confidence, cue_gate_enabled=cue_gate_enabled)
    return twin_cuts, twin_result.ads, twin_low_confidence, twin_result.rejected


def _refine_and_validate(slug, episode_id, all_ads, segments, audio_path,
                          episode_description, episode_duration, min_cut_confidence,
                          podcast_name, skip_patterns=False, positional_prior=None,
                          max_ad_duration_override=None, cue_gate_enabled=False,
                          audio_analysis=None, podcast_id=None, keep_ads=None,
                          cue_only_safety=None, cue_unproven_template_ids=None,
                          apply_heuristic_rolls=True, segment_actions=None, *,
                          corrections, transcript_spans=None, description_trim=None,
                          loop_runs=None, chapter_markers=None, hold_for_review=None):
    """Pipeline stage: refine ad boundaries, detect rolls, validate, gate by confidence.

    ``keep_ads`` are keep-partitioned markers, passed so boundary extension,
    the merges and the heuristic rolls treat them as barriers though they left ``all_ads``.
    ``cue_only_safety``/``cue_unproven_template_ids`` pass to the validator (None
    outside cue_only runs). ``apply_heuristic_rolls`` is False under cue_only,
    where cuts must come only from cue and pattern-DB evidence; it also skips the
    in-episode repeat search. ``segment_actions``
    is the resolved category -> action map, so the validator's merge never folds
    ads whose categories resolve to different actions.

    Returns (ads_to_remove, all_ads_with_validation).
    """
    # Load corrections first: the filler-gap merge needs the FP ranges so it
    # does not collapse a span the user rejected.
    false_positive_corrections, confirmed_corrections = corrections

    # Boundary refinement
    all_ads = _refine_boundaries(all_ads, segments, db=db,
                                 false_positive_corrections=false_positive_corrections,
                                 podcast_name=podcast_name,
                                 keep_ads=keep_ads)

    # Heuristic pre/post-roll detection
    if apply_heuristic_rolls:
        # cue_only cuts only from cue and pattern evidence.
        _apply_heuristic_rolls(slug, episode_id, all_ads, segments, podcast_name,
                                episode_duration, skip_patterns, db,
                                audio_analysis=audio_analysis, keep_ads=keep_ads)

    # A description chapter cut is appended after refinement so no merge or snap step touches it.
    # Matched publisher chapters replace the description rule's markers.
    chapters = chapter_markers or _description_chapter_markers(
        episode_description, episode_duration, description_trim)
    all_ads = [*all_ads, *chapters]
    for chapter in chapters:
        audio_logger.info(
            f"[{slug}:{episode_id}] Chapter trim: "
            f"{chapter['start']:.1f}s-{chapter['end']:.1f}s ({chapter['reason']})")

    # Validation
    if not all_ads:
        return [], []

    validator = _build_validator(
        episode_duration, segments, episode_description,
        false_positive_corrections=false_positive_corrections,
        confirmed_corrections=confirmed_corrections,
        min_cut_confidence=min_cut_confidence,
        positional_prior=positional_prior,
        max_ad_duration_override=max_ad_duration_override,
        cue_gate_enabled=cue_gate_enabled,
        podcast_id=podcast_id,
        podcast_name=podcast_name,
        cue_only_safety=cue_only_safety,
        cue_unproven_template_ids=cue_unproven_template_ids,
        transcript_spans=transcript_spans,
        loop_runs=loop_runs,
        kept_spans=keep_ads,
        hold_for_review=(resolve_hold_for_review(db, slug)
                         if hold_for_review is None else hold_for_review),
    )
    validation_result = validator.validate(
        all_ads, audio_analysis=audio_analysis, actions_map=segment_actions)

    audio_logger.info(
        f"[{slug}:{episode_id}] Validation: "
        f"{validation_result.accepted} accepted, "
        f"{validation_result.reviewed} review, "
        f"{validation_result.rejected} rejected"
    )

    # Confidence gating: ACCEPT = cut, REJECT = keep, REVIEW = threshold check
    ads_to_remove, low_confidence_count = _gate_validation_by_confidence(
        slug, episode_id, validation_result.ads, min_cut_confidence,
        cue_gate_enabled=cue_gate_enabled,
    )

    all_ads_with_validation = validation_result.ads

    # Like heuristic rolls, the repeat search adds cuts beyond cue and pattern evidence.
    twin_cuts, twin_ads, twin_low_confidence, twin_rejected = _validate_repeat_twins(
        slug, episode_id, validator, ads_to_remove, all_ads_with_validation, keep_ads,
        segments, audio_path, episode_duration, segment_actions, min_cut_confidence,
        db=db, false_positive_corrections=false_positive_corrections, podcast_name=podcast_name,
        audio_analysis=audio_analysis, cue_gate_enabled=cue_gate_enabled,
    ) if apply_heuristic_rolls else ([], [], 0, 0)
    if twin_ads:
        ads_to_remove = sorted([*ads_to_remove, *twin_cuts], key=lambda ad: ad['start'])
        all_ads_with_validation = sorted(
            [*all_ads_with_validation, *twin_ads], key=lambda ad: ad['start'])
        low_confidence_count += twin_low_confidence
        validation_result.rejected += twin_rejected

    storage.save_combined_ads(slug, episode_id, all_ads_with_validation)

    rejected_count = validation_result.rejected
    if rejected_count > 0 or low_confidence_count > 0:
        audio_logger.info(
            f"[{slug}:{episode_id}] Kept in audio: {rejected_count} rejected, "
            f"{low_confidence_count} low-confidence (<{min_cut_confidence:.0%})"
        )

    return ads_to_remove, all_ads_with_validation
