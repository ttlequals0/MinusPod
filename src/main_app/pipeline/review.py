"""Ad reviewer runs for pass 1 and pass 2, including hold release."""

import logging
from dataclasses import replace
from ad_reviewer import (
    AdReviewer, abstain_hold_reason, clear_open_edge_hold, is_contradiction_hold, mark_reviewer_hold,
    overruled_trim_holds, settle_open_edge, split_open_edge_pool, split_resurrection_pool,
    stamp_reviewer_fields,
)

import run_context
from audio_processor import get_replacement_duration
from database.settings import registry_default
from llm_route import review_route_is_systemone
from utils.markers import (EDGE_TOLERANCE, PATTERN_OPEN_EDGE, UNPROTECTED_MEMBER_STAGES, carve_fragment,
                           clip_merge_spans, false_positive_barriers, hard_member_spans, held_window_blockers,
                           invalidate_tail_provenance, merge_runs, set_reviewer_locks,
                           spans_match, subtract_spans, usable_reviewer_proposal)

from utils.time import (
    adjust_timestamp, overlap_seconds, span_inside_any_cut,
)

from config import (
    MIN_AD_DURATION, MIN_CUT_CONFIDENCE, MERGE_GAP_SECONDS, HOLD_REASON_ESTIMATED_PATTERN,
    HOLD_REASON_REVIEWER_CONTRADICTION,
    HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT, HOLD_REASON_TRANSCRIPT_DIFFERENTIAL, OVERRULED_TRIM_KEY,
    resolve_feed_cue_settings, resolve_max_boundary_shift,
)

from llm_capabilities import (
    PASS_REVIEWER_1, PASS_REVIEWER_2,
    clear_fallback,
)

from main_app.verification_reconciliation import Pass2Ledger
from main_app.pipeline import common
from main_app.pipeline.shared import (db, storage, ad_detector)

audio_logger = logging.getLogger('podcast.audio')


def _build_reviewer(db, ad_detector) -> AdReviewer:
    # No llm_client: the reviewer resolves its own route (possibly a
    # different provider than detection) per review() call.
    return AdReviewer(
        db=db,
        sponsor_service=getattr(ad_detector, 'sponsor_service', None),
        sponsor_history_provider=ad_detector._build_known_pattern_hint,
    )


def _snip_short_asks(slug) -> bool:
    """The feed's resolved snip_short_asks; off when it cannot be read."""
    try:
        return bool(db.resolve_feed_bool(slug, 'snip_short_asks', 'snip_short_asks'))
    except Exception as e:
        audio_logger.warning(f"[{slug}] Could not resolve snip_short_asks: {e}")
        return False


def _build_episode_meta(slug, episode_id, podcast_id, podcast_name,
                        episode_title, podcast_description, episode_description,
                        audio_analysis=None, effective_category_actions=None,
                        hard_barriers=None, min_cut_confidence=None,
                        protected_spans=None, detection_notes=None):
    return {
        'podcast_name': podcast_name,
        'episode_title': episode_title,
        'episode_description': episode_description,
        'podcast_description': podcast_description,
        'detection_notes': detection_notes,
        'slug': slug,
        'episode_id': episode_id,
        'podcast_id': podcast_id,
        # Optional: the reviewer renders audio_cue signals near ad boundaries
        # into the per-ad prompt. Pass-2 passes None: its analysis is in
        # processed-audio coordinates, not the original-audio spans (#350).
        'audio_analysis': audio_analysis,
        'cue_min_confidence': (resolve_feed_cue_settings(db, podcast_id)['snap_confidence']
                               if audio_analysis is not None else None),
        'effective_category_actions': effective_category_actions,
        # Kept audio in the reviewer's coordinates; a widened edge stops at it.
        'hard_barriers': hard_barriers,
        # Confidence a transcript member needs before its precise edge softens a fingerprint's.
        'min_cut_confidence': min_cut_confidence,
        # Labelled keeps and user rejections the reviewer prompt lists as hard limits.
        'protected_spans': protected_spans,
        'snip_short_asks': _snip_short_asks(slug),
    }


def _labelled_protected_spans(keeps, user_rejects):
    """Hard protection sources labelled for the reviewer prompt, original time."""
    return ([{'start': k['start'], 'end': k['end'], 'kind': 'keep',
              'category': k.get('category')} for k in keeps or []]
            + [{'start': r['start'], 'end': r['end'], 'kind': 'user_reject'}
               for r in user_rejects or []])


def _log_reviewer_verdicts(slug, episode_id, pass_num, verdicts):
    """Log the per-verdict counts for a reviewer pass."""
    audio_logger.info(
        f"[{slug}:{episode_id}] Reviewer pass {pass_num} verdicts: "
        f"{sum(1 for v in verdicts if v.verdict == 'confirmed')} confirmed, "
        f"{sum(1 for v in verdicts if v.verdict == 'adjust')} adjusted, "
        f"{sum(1 for v in verdicts if v.verdict == 'reject')} rejected, "
        f"{sum(1 for v in verdicts if v.verdict == 'resurrect')} resurrected, "
        f"{sum(1 for v in verdicts if v.verdict == 'failure')} failed"
    )


def _hold_pass2_verdict(v, proc_ad, held_ad, v_ads_to_cut, v_ads_for_ui, v_ads_held,
                        apply=None):
    """Pull a pass-2 ad from the cuts and file its original-time marker as held; False when none."""
    if proc_ad in v_ads_to_cut:
        v_ads_to_cut.remove(proc_ad)
    if proc_ad is not None:
        proc_ad['was_cut'] = False
        stamp_reviewer_fields(proc_ad, v)
    if held_ad is None:
        return False
    (apply or _apply_reviewer_verdict_to_ad)(held_ad, v)
    if held_ad in v_ads_for_ui:
        v_ads_for_ui.remove(held_ad)
    if held_ad not in v_ads_held:
        v_ads_held.append(held_ad)
    return True


def _stopped_at_cuts(v, cuts, neighbours, cap, duration):
    """The adjusted span stopped at pass-1 cuts the way a human is offered it, else None."""
    pieces = subtract_spans([(v.adjusted_start, v.adjusted_end)],
                            [(cut['start'], cut['end']) for cut in cuts])
    # Audio on both sides of a cut is not one span: a human decides.
    if len(pieces) != 1 or pieces[0] == (v.adjusted_start, v.adjusted_end):
        return None
    # The marker's own bounds are the span: the reviewer's extension was all cut audio.
    if spans_match(*pieces[0], v.original_start, v.original_end, EDGE_TOLERANCE):
        return v.original_start, v.original_end
    proposal = {'reviewer_proposed_start': pieces[0][0], 'reviewer_proposed_end': pieces[0][1]}
    return usable_reviewer_proposal(
        proposal, v.original_start, v.original_end, cap,
        held_window_blockers(neighbours, None, True), duration)


def _outside_cuts(spans, cuts):
    """The parts of spans no cut covers, without slivers of EDGE_TOLERANCE or less."""
    return tuple(span for span in subtract_spans(spans, [(c['start'], c['end']) for c in cuts])
                 if span[1] - span[0] > EDGE_TOLERANCE)


def _apply_pass2_reviewer(ctx, v_ads_to_cut, v_ads_for_ui, v_ads_held,
                           verification_ads_processed, verification_ads_original,
                           original_segments, min_cut_confidence,
                           cue_gate_enabled=False, pass1_cuts=None,
                           protected_original_ranges=None, segment_actions=None,
                           protected_spans=None, ledger=None, hard_barriers=None,
                           original_duration=None):
    """Run the reviewer on pass 2 results, in original transcript coordinates.

    Mutates ``v_ads_to_cut``, ``v_ads_for_ui`` and ``v_ads_held`` in place.
    Maps adjustments only to surviving, unprotected pass-1 output; redundant
    spans are dropped and ambiguous proposals become holds.

    Contradiction holds (confirmed/adjust verdict whose reasoning denies the ad)
    divert the ad into ``v_ads_held`` as an original-coordinate pending-review
    marker, like pass-1 holds from _apply_reviewer_verdict_to_ad. The reviewer's
    accepted pool is ``v_ads_for_ui`` (original coords), so no mapping is needed.

    ``cue_gate_enabled``: suppresses resurrection entirely, since a resurrected
    non-held reject would become a cue-less auto-cut, violating the gate.
    """
    ledger = ledger or Pass2Ledger()
    slug = ctx.slug
    episode_id = ctx.episode_id
    podcast_name = ctx.podcast_name
    episode_title = ctx.episode_title
    podcast_description = ctx.podcast_description
    episode_description = ctx.episode_description
    clear_fallback(episode_id, PASS_REVIEWER_2)

    if not _reviewer_will_run(db, 2, slug, episode_id):
        return

    accepted_originals = list(v_ads_for_ui)
    if not accepted_originals and not verification_ads_original:
        return

    if cue_gate_enabled:
        eligible_originals = []
    else:
        eligible_originals = split_resurrection_pool(
            verification_ads_original, accepted_originals, min_cut_confidence
        )
    if not accepted_originals and not eligible_originals:
        return

    common._publish_status('update_job_stage', slug, episode_id, "pass2:reviewing", 90)

    podcast_id = ctx.podcast_id

    audio_logger.info(
        f"[{slug}:{episode_id}] Reviewer pass 2: "
        f"{len(accepted_originals)} accepted + {len(eligible_originals)} resurrection-eligible"
    )

    reviewer = _build_reviewer(db, ad_detector)
    episode_meta = _build_episode_meta(
        slug, episode_id, podcast_id, podcast_name,
        episode_title, podcast_description, episode_description,
        effective_category_actions=segment_actions,
        hard_barriers=hard_barriers,
        min_cut_confidence=min_cut_confidence,
        protected_spans=protected_spans,
        detection_notes=ctx.detection_notes,
    )
    pass2_model = ad_detector.get_verification_model()
    pass2_provider = ad_detector.get_verification_provider()
    result = reviewer.review(
        accepted_ads=accepted_originals,
        resurrection_eligible=eligible_originals,
        segments=original_segments or [],
        episode_meta=episode_meta,
        pass_num=2,
        pass_model=pass2_model,
        pass_provider=pass2_provider,
    )

    # Index by (start, end) so verdict application is O(V), not O(V*N).
    original_to_processed = {
        (orig.get('start'), orig.get('end')): proc
        for orig, proc in zip(verification_ads_original, verification_ads_processed, strict=True)
    }
    ui_by_key = {(a.get('start'), a.get('end')): a for a in v_ads_for_ui}
    original_by_key = {(a.get('start'), a.get('end')): a for a in verification_ads_original}

    effective_verdicts = list(result.verdicts)
    cap = resolve_max_boundary_shift(db)
    all_markers = [*v_ads_for_ui, *v_ads_held, *verification_ads_original]
    for idx, v in enumerate(result.verdicts):
        key = (v.original_start, v.original_end)
        proc_ad = original_to_processed.get(key)
        ui_ad = ui_by_key.get(key)

        held_ad = ui_ad or original_by_key.get(key)
        lists = (v_ads_to_cut, v_ads_for_ui, v_ads_held)
        if v.inconclusive_hold:
            _hold_pass2_verdict(v, proc_ad, held_ad, *lists)
            continue

        if v.boundary_conflict:
            if not _hold_pass2_verdict(v, proc_ad, held_ad, *lists):
                audio_logger.warning(
                    f"[{slug}:{episode_id}] Pass 2 reviewer boundary conflict @ "
                    f"{v.original_start:.1f}s has no original marker"
                )
            continue

        # Checked before the adjust->confirmed coercion so a held adjust is not
        # coerced into a full-span cut.
        if v.pool == 'accepted' and is_contradiction_hold(
                v.verdict, v.reasoning, v.structured_is_ad):
            if not _hold_pass2_verdict(v, proc_ad, held_ad, *lists):
                audio_logger.warning(
                    f"[{slug}:{episode_id}] Pass 2 contradiction hold @ "
                    f"{v.original_start:.1f}s has no original twin; "
                    f"removed from cut list without a held marker"
                )
            continue

        if v.verdict == 'adjust':
            adjusted_start, adjusted_end = v.adjusted_start, v.adjusted_end
            if (adjusted_start is None or adjusted_end is None
                    or adjusted_end <= adjusted_start):
                adjusted_start, adjusted_end = None, None
            cuts = pass1_cuts or []
            if (adjusted_start is not None
                    and span_inside_any_cut(adjusted_start, adjusted_end, cuts)):
                if proc_ad in v_ads_to_cut:
                    v_ads_to_cut.remove(proc_ad)
                if proc_ad is not None:
                    proc_ad['was_cut'] = False
                if ui_ad in v_ads_for_ui:
                    v_ads_for_ui.remove(ui_ad)
                if held_ad is not None:
                    ledger.record(held_ad, 'covered')
                continue
            # A proposal running into a pass-1 cut on one side stops at it, as the human path would offer.
            if adjusted_start is not None:
                neighbours = [m for m in all_markers if not spans_match(
                    m.get('start'), m.get('end'), v.original_start, v.original_end, EDGE_TOLERANCE)]
                stopped = _stopped_at_cuts(v, cuts, neighbours, cap, original_duration)
                if stopped is not None:
                    # An edge the clip moved no longer carries the reviewer's choice.
                    proposed = {'start': adjusted_start, 'end': adjusted_end}
                    clipped = {'start': stopped[0], 'end': stopped[1]}
                    locked = tuple(edge for edge in v.locked_edges if clipped[edge] == proposed[edge])
                    adjusted_start, adjusted_end = stopped
                    # No edge moved: no lock, and stamped as the plain confirmed branch does.
                    unchanged = spans_match(*stopped, v.original_start, v.original_end,
                                            EDGE_TOLERANCE)
                    v = replace(v, adjusted_start=adjusted_start, adjusted_end=adjusted_end,
                                locked_edges=() if unchanged else locked,
                                verdict='confirmed' if unchanged else v.verdict)
                    effective_verdicts[idx] = v
            # Touching a pass-1 cut edge is not crossing it.
            crosses_cut = adjusted_start is None or any(
                overlap_seconds(adjusted_start, adjusted_end, cut['start'], cut['end']) > 0
                for cut in cuts)
            # An edge clamped onto a protected range touches it without taking its audio.
            crosses_protected = (adjusted_start is not None and any(
                overlap_seconds(adjusted_start, adjusted_end,
                                protected['start'], protected['end']) > 0
                for protected in (protected_original_ranges or [])))
            if crosses_cut or crosses_protected or proc_ad is None or ui_ad is None:
                def hold_crossing(ad, v, lo=adjusted_start, hi=adjusted_end):
                    stamp_reviewer_fields(ad, v)
                    ad.update(was_cut=False, held_for_review=True,
                              hold_reason=HOLD_REASON_REVIEWER_CONTRADICTION)
                    if lo is not None:
                        ad.update(reviewer_proposed_start=lo, reviewer_proposed_end=hi)
                _hold_pass2_verdict(v, proc_ad, held_ad, *lists, apply=hold_crossing)
                continue
            beep = get_replacement_duration()
            proc_ad['start'] = adjust_timestamp(adjusted_start, cuts, beep)
            proc_ad['end'] = adjust_timestamp(adjusted_end, cuts, beep)
            # Held parts stay clear of cuts pass 1 already made.
            v = replace(v, overruled_spans=_outside_cuts(v.overruled_spans, cuts))
            v_ads_held.extend(_apply_reviewer_verdict_to_ad(ui_ad, v))
            stamp_reviewer_fields(proc_ad, v)
            invalidate_tail_provenance(proc_ad, proc_ad['end'])
            continue

        if v.verdict == 'reject':
            if proc_ad in v_ads_to_cut:
                v_ads_to_cut.remove(proc_ad)
            if ui_ad is not None:
                stamp_reviewer_fields(ui_ad, v)
                ui_ad['was_cut'] = False
                ui_ad['source'] = 'reviewer'
                v_ads_for_ui.remove(ui_ad)
                ledger.record(ui_ad, 'rejected:reviewer')
            # Evidence floor (ad_reviewer.reject_hold_evidence): a reject over
            # measured evidence is held for a human, not dropped.
            if v.reject_hold_reason:
                _hold_pass2_verdict(v, proc_ad, held_ad, *lists)
            continue

        if v.verdict == 'resurrect':
            if (original_by_key.get(key) or {}).get('held_for_review'):
                continue
            if proc_ad is None:
                # Without a processed-coord twin we cannot add to the recut
                # list; UI would falsely show it cut. Drop the resurrection
                # rather than create that mismatch.
                audio_logger.warning(
                    f"[{slug}:{episode_id}] Pass 2 resurrect dropped "
                    f"@ {v.original_start:.1f}s: no processed-coord twin"
                )
                continue
            if proc_ad not in v_ads_to_cut:
                proc_ad['was_cut'] = True
                proc_ad['detection_stage'] = 'verification'
                proc_ad['source'] = 'reviewer'
                stamp_reviewer_fields(proc_ad, v)
                v_ads_to_cut.append(proc_ad)
            orig_ad = original_by_key.get(key)
            if orig_ad is not None:
                orig_ad['was_cut'] = True
                orig_ad['detection_stage'] = 'verification'
                orig_ad['source'] = 'reviewer'
                stamp_reviewer_fields(orig_ad, v)
                if orig_ad not in v_ads_for_ui:
                    v_ads_for_ui.append(orig_ad)
            continue

        # confirmed or failure: stamp reviewer fields without mutating cuts.
        if proc_ad is not None:
            stamp_reviewer_fields(proc_ad, v)
        if ui_ad is not None:
            stamp_reviewer_fields(ui_ad, v)

    _log_reviewer_verdicts(slug, episode_id, 2, effective_verdicts)


# Back-to-back reads place their shared boundary independently; cuts this close merge anyway,
# so clipping a read to abut a released span only shrinks the read.
RELEASED_EDGE_JITTER = MERGE_GAP_SECONDS


def _clip_to_released(lo, hi, released):
    """Clip a read that reaches up to RELEASED_EDGE_JITTER into a released span's edge."""
    for r in sorted(released, key=lambda s: s['start']):
        if not EDGE_TOLERANCE < overlap_seconds(lo, hi, r['start'], r['end']) <= RELEASED_EDGE_JITTER:
            continue
        if r['start'] <= lo < r['end'] < hi:
            lo = r['end']
        elif lo < r['start'] < hi <= r['end']:
            hi = r['start']
    return lo, hi


def _released_span(v, sub, hold, barriers, released=(), min_cut_confidence=None):
    """(released span, outside pieces) for a successful review of a hold subspan, or None."""
    if (not v.success or v.inconclusive_hold or v.boundary_conflict
            or is_contradiction_hold(v.verdict, v.reasoning, v.structured_is_ad)):
        return None
    min_conf = MIN_CUT_CONFIDENCE if min_cut_confidence is None else min_cut_confidence
    if v.verdict == 'confirmed':
        lo, hi = sub['start'], sub['end']
    elif v.verdict == 'adjust' and v.adjusted_start is not None and v.adjusted_end is not None:
        lo, hi = v.adjusted_start, v.adjusted_end
        # The carved sub has no members, so a trim that drops one the hold carries is ignored.
        members = [m for m in hard_member_spans(hold, hold['start'], hold['end'], min_conf)
                   if m.get('stage') not in UNPROTECTED_MEMBER_STAGES
                   and overlap_seconds(m['start'], m['end'], sub['start'], sub['end']) > 0]
        if AdReviewer._proposal_conflicts_with_protection(
                hold, lo, hi, hold['start'], hold['end'], min_conf, members=members):
            lo, hi = sub['start'], sub['end']
    else:
        return None
    lo, hi = _clip_to_released(lo, hi, released)
    span, outside = (lo, hi), []
    if any(b - a > EDGE_TOLERANCE for a, b in subtract_spans(
            [(lo, hi)], [(hold['start'], hold['end']), (sub['start'], sub['end'])])):
        # A covering adjust releases its part inside the hold; the rest is a new candidate.
        if (lo > sub['start'] + EDGE_TOLERANCE or hi < sub['end'] - EDGE_TOLERANCE
                or overlap_seconds(lo, hi, hold['start'], hold['end']) <= EDGE_TOLERANCE):
            return None
        span = (max(lo, hold['start']), min(hi, hold['end']))
        outside = [(a, b) for a, b in subtract_spans([(lo, hi)], [(hold['start'], hold['end'])])
                   if b - a > EDGE_TOLERANCE]
    if span[1] - span[0] < MIN_AD_DURATION:
        return None
    # The whole reviewed read, outside pieces included, must stay clear of barriers.
    if any(overlap_seconds(lo, hi, b['start'], b['end']) > EDGE_TOLERANCE
           for b in barriers):
        return None
    return {'start': span[0], 'end': span[1]}, outside


def _outside_candidates(pieces, pass1_cuts, covered, ledger):
    """Pass-2 (processed, original) pairs for (start, end, verdict, sub) pieces outside holds."""
    spans = [(c['start'], c['end']) for c in [*pass1_cuts, *covered]]
    parts = sorted([(a, b, v, sub) for lo, hi, v, sub in pieces
                    for a, b in subtract_spans([(lo, hi)], spans) if b - a > EDGE_TOLERANCE],
                   key=lambda part: part[:2])
    beep = get_replacement_duration()
    pairs = []
    # Overlapping pieces from covering adjusts on different holds become one candidate.
    for a, b in merge_runs([part[:2] for part in parts], gap=EDGE_TOLERANCE):
        _a, _b, v, sub = next(part for part in parts if part[0] == a)
        orig = carve_fragment(sub, a, b)
        orig.pop('held_for_review', None)
        orig.update(source='reviewer', reason=v.reasoning or sub.get('reason'))
        if b - a < MIN_AD_DURATION:
            ledger.record(orig, 'dropped:short_fragment')
            continue
        pairs.append((carve_fragment(orig, adjust_timestamp(a, pass1_cuts, beep),
                                     adjust_timestamp(b, pass1_cuts, beep)), orig))
    return pairs


def _review_held_spans(ctx, subs, original_segments, protection, segment_actions,
                       min_cut_confidence):
    """One pass-2 reviewer call over original-time subspans of holds."""
    reviewer = _build_reviewer(db, ad_detector)
    episode_meta = _build_episode_meta(
        ctx.slug, ctx.episode_id, ctx.podcast_id, ctx.podcast_name,
        ctx.episode_title, ctx.podcast_description, ctx.episode_description,
        effective_category_actions=segment_actions,
        hard_barriers=protection.hard_orig, min_cut_confidence=min_cut_confidence,
        protected_spans=protection.hard_labelled,
        detection_notes=ctx.detection_notes)
    return reviewer.review(
        accepted_ads=subs,
        resurrection_eligible=[],
        segments=original_segments or [],
        episode_meta=episode_meta,
        pass_num=2,
        pass_model=ad_detector.get_verification_model(),
        pass_provider=ad_detector.get_verification_provider(),
    )


def _review_hold_release_candidates(ctx, candidates, original_segments,
                                    protection, segment_actions=None,
                                    min_cut_confidence=None, pass1_cuts=None,
                                    covered=(), ledger=None):
    """Review pass-2 subspans inside holds; returns (released count, outside-hold candidate pairs)."""
    if not candidates or not _reviewer_will_run(db, 2, ctx.slug, ctx.episode_id):
        return 0, []
    ledger = ledger or Pass2Ledger()
    pass1_cuts = pass1_cuts or []
    result = _review_held_spans(
        ctx, [orig_sub for orig_sub, _hold in candidates], original_segments,
        protection, segment_actions, min_cut_confidence)
    by_key = {(sub['start'], sub['end']): (sub, hold) for sub, hold in candidates}
    released = 0
    released_by_hold = {}
    outside_pieces = []
    for v in result.verdicts:
        sub, hold = by_key.get((v.original_start, v.original_end), (None, None))
        if hold is None:
            continue
        prior = released_by_hold.get(id(hold), [])
        first = not prior
        # A fast-path corroboration already owns the hold's approved span.
        if first and (hold.get('pass2_reviewed_release') or hold.get('pass2_corroborated')):
            continue
        result_span = _released_span(v, sub, hold, [
            *protection.barriers_orig(exclude=[hold]), *prior], released=prior,
            min_cut_confidence=min_cut_confidence)
        if result_span is None:
            reason = v.reasoning or f"Review returned {v.verdict}"
            # Diagnostic only: no reviewer_verdict, source or reviewer_reasoning on the hold.
            if first:
                hold['pass2_hold_review'] = {
                    'span': [float(sub['start']), float(sub['end'])],
                    'verdict': v.verdict, 'reason': reason}
                outcome = 'the hold stays whole'
            else:
                outcome = (f"subspan {sub['start']:.1f}s-{sub['end']:.1f}s of hold "
                           f"{hold['start']:.1f}s-{hold['end']:.1f}s stays held")
            audio_logger.info(
                f"[{ctx.slug}:{ctx.episode_id}] Review of {sub['start']:.1f}s-"
                f"{sub['end']:.1f}s inside hold {hold['start']:.1f}s-"
                f"{hold['end']:.1f}s returned {v.verdict}; {outcome}. "
                f"Reason: {reason}")
            continue
        span, outside = result_span
        if first:
            hold['pass2_reviewed_release'] = span
            hold['pass2_corroborated'] = True
            hold['pass2_corroborated_span'] = dict(span)
            hold.setdefault('validation', {}).setdefault('flags', []).append(
                'INFO: Pass-2 subspan confirmed by review')
        hold.pop('pass2_hold_review', None)
        released_by_hold.setdefault(id(hold), []).append(span)
        hold['pass2_released_spans'] = sorted(
            released_by_hold[id(hold)], key=lambda s: s['start'])
        released += 1
        outside_pieces.extend((a, b, v, sub) for a, b in outside)
        note = ''
        if outside:
            note = "; outside the hold: " + ', '.join(f"{a:.1f}s-{b:.1f}s" for a, b in outside)
        audio_logger.info(
            f"[{ctx.slug}:{ctx.episode_id}] Review released {span['start']:.1f}s-"
            f"{span['end']:.1f}s of hold {hold['start']:.1f}s-{hold['end']:.1f}s{note}")
    outside_pairs = _outside_candidates(outside_pieces, pass1_cuts, covered, ledger)
    if outside_pieces:
        # Parts already cut in pass 1 or found by pass 2 are not sent again.
        sent = ', '.join(f"{o['start']:.1f}s-{o['end']:.1f}s" for _p, o in outside_pairs)
        audio_logger.info(
            f"[{ctx.slug}:{ctx.episode_id}] Outside-hold parts sent as pass-2 "
            f"candidates: {sent or 'none'}")
    return released, outside_pairs


def _hold_released_spans(hold):
    """Copies of the spans pass 2 released from a hold."""
    spans = hold.get('pass2_released_spans') or [hold.get('pass2_corroborated_span')]
    return [dict(s) for s in spans if s]


def _hold_remainder_candidates(holds, reviewed=()):
    """(original_sub, hold) for each unreviewed piece a pass-2 release left of a transcript-gap hold."""
    candidates = []
    for hold in holds:
        if (hold.get('hold_reason') != HOLD_REASON_TRANSCRIPT_DIFFERENTIAL
                or not hold.get('pass2_corroborated')):
            continue
        released = _hold_released_spans(hold)
        if not released:
            continue
        judged = [(sub['start'], sub['end']) for sub, owner in reviewed if owner is hold]
        left = subtract_spans([(hold['start'], hold['end'])],
                              [(s['start'], s['end']) for s in released] + judged)
        for a, b in left:
            if b - a >= MIN_AD_DURATION:
                sub = carve_fragment(hold, a, b)
                sub['held_for_review'] = True
                candidates.append((sub, hold))
    return candidates


def _review_hold_remainders(ctx, holds, original_segments, protection,
                            segment_actions=None, min_cut_confidence=None, reviewed=()):
    """Review once what pass 2 left of partly released transcript-gap holds; returns holds changed."""
    candidates = _hold_remainder_candidates(holds, reviewed)
    if not candidates or not _reviewer_will_run(db, 2, ctx.slug, ctx.episode_id):
        return 0
    result = _review_held_spans(
        ctx, [sub for sub, _hold in candidates], original_segments, protection,
        segment_actions, min_cut_confidence)
    by_key = {(sub['start'], sub['end']): (sub, hold) for sub, hold in candidates}
    changed = set()
    for v in result.verdicts:
        sub, hold = by_key.get((v.original_start, v.original_end), (None, None))
        if hold is None:
            continue
        released = _released_span(v, sub, hold, protection.barriers_orig(exclude=[hold]),
                                  min_cut_confidence=min_cut_confidence)
        lo, hi = ((max(released[0]['start'], sub['start']), min(released[0]['end'], sub['end']))
                  if released else (0.0, 0.0))
        if hi - lo < MIN_AD_DURATION:
            audio_logger.info(
                f"[{ctx.slug}:{ctx.episode_id}] Review of remainder {sub['start']:.1f}s-"
                f"{sub['end']:.1f}s of hold {hold['start']:.1f}s-{hold['end']:.1f}s "
                f"returned {v.verdict}; it stays held. Reason: "
                f"{v.reasoning or 'none given'}")
            continue
        hold['pass2_released_spans'] = sorted(
            [*_hold_released_spans(hold), {'start': lo, 'end': hi}], key=lambda s: s['start'])
        if id(hold) not in changed:
            hold.setdefault('validation', {}).setdefault('flags', []).append(
                'INFO: Hold remainder confirmed by review')
            changed.add(id(hold))
        audio_logger.info(
            f"[{ctx.slug}:{ctx.episode_id}] Hold remainder confirmed by review: released "
            f"{lo:.1f}s-{hi:.1f}s of hold {hold['start']:.1f}s-{hold['end']:.1f}s")
    return len(changed)


def _hold_adjustments_crossing_final_holds(processed_ads, original_ads, held_ads):
    """Hold adjusted pass-2 cuts that overlap a sibling hold from the same batch."""
    changed = True
    while changed:
        changed = False
        for processed, original in list(zip(processed_ads, original_ads, strict=False)):
            if not original.get('reviewer_moved') or not any(
                    overlap_seconds(original['start'], original['end'],
                                    held['start'], held['end']) > 0
                    for held in held_ads):
                continue
            proposed_start, proposed_end = original['start'], original['end']
            original['start'] = original.get('reviewer_original_start', proposed_start)
            original['end'] = original.get('reviewer_original_end', proposed_end)
            original['reviewer_proposed_start'] = proposed_start
            original['reviewer_proposed_end'] = proposed_end
            original['was_cut'] = False
            original['held_for_review'] = True
            original['hold_reason'] = HOLD_REASON_REVIEWER_CONTRADICTION
            processed['was_cut'] = False
            processed_ads.remove(processed)
            original_ads.remove(original)
            held_ads.append(original)
            changed = True


def _ad_review_enabled(db) -> bool:
    """Read the LLM ad reviewer flag; a missing row means the registry default."""
    try:
        value = db.get_setting('enable_ad_review')
    except Exception:
        return False
    if value is None:
        value = registry_default('enable_ad_review')
    return str(value or '').strip().lower() == 'true'


def _reviewer_will_run(db, pass_num, slug=None, episode_id=None) -> bool:
    """Reviewer enabled and not routed to System One; logs one skip warning per episode."""
    if not _ad_review_enabled(db):
        return False
    try:
        blocked = review_route_is_systemone(db, 'verification' if pass_num == 2 else 'detection')
    except Exception:
        blocked = False
    if not blocked:
        return True
    ctx = run_context.current()
    if ctx is None or not ctx.reviewer_skip_logged:
        if ctx is not None:
            ctx.reviewer_skip_logged = True
        audio_logger.info(
            f"[{slug}:{episode_id}] Reviewer skipped: System One cannot review. "
            "Pick a different review provider under Settings > AI models to use it.")
    return False


def _apply_reviewer_verdict_to_ad(ad, v):
    """Merge a single reviewer verdict into the master ad dict, in place.

    Returns the extra holds for audio the clamp rules put back past a trim; built before the bounds move."""
    extra_holds = overruled_trim_holds(ad, v)
    if v.inconclusive_hold:
        # A one-edge match keeps its own reason: the reviewer said nothing about the open edge.
        mark_reviewer_hold(ad, v, HOLD_REASON_ESTIMATED_PATTERN if ad.get(PATTERN_OPEN_EDGE)
                           else abstain_hold_reason(v))
        return []
    if v.boundary_conflict:
        mark_reviewer_hold(ad, v, HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT)
        ad['reviewer_boundary_conflict'] = True
        ad['reviewer_proposed_start'] = v.adjusted_start
        ad['reviewer_proposed_end'] = v.adjusted_end
        if v.overruled_trim:
            ad[OVERRULED_TRIM_KEY] = True
        return []
    stamp_reviewer_fields(ad, v)
    if is_contradiction_hold(v.verdict, v.reasoning, v.structured_is_ad):
        # Contradiction guard (spec 1.4): hold for a human, never auto-reject.
        # Boundaries stay at the pass-1 values; an "adjust" whose reasoning
        # denies the ad exists is not a boundary correction to trust.
        ad['was_cut'] = False
        ad['held_for_review'] = True
        ad['hold_reason'] = HOLD_REASON_REVIEWER_CONTRADICTION
        ad['source'] = 'reviewer'
        ad['reviewer_contradiction'] = True
        # Keep the reviewer's proposed trim so the UI can offer approving the
        # trimmed span. Adjust verdicts carry adjusted_* natively; confirmed ones
        # only when trim-recovery reconstructed it (ad_reviewer._recover_contradiction_trim).
        if (v.adjusted_start is not None
                and v.adjusted_end is not None):
            ad['reviewer_proposed_start'] = v.adjusted_start
            ad['reviewer_proposed_end'] = v.adjusted_end
        return []
    if v.verdict == 'adjust':
        ad['reviewer_moved'] = True
        ad['reviewer_original_start'] = v.original_start
        ad['reviewer_original_end'] = v.original_end
        invalidate_tail_provenance(ad, v.adjusted_end)
        ad['start'] = v.adjusted_start
        ad['end'] = v.adjusted_end
        set_reviewer_locks(ad, v.locked_edges)
        clip_merge_spans(ad, v.adjusted_start, v.adjusted_end)
    elif v.verdict == 'reject':
        ad['was_cut'] = False
        ad['source'] = 'reviewer'
        # Evidence floor (ad_reviewer.reject_hold_evidence): a reject over
        # measured evidence is a disagreement a human settles, not a drop.
        if v.reject_hold_reason:
            ad['held_for_review'] = True
            ad['hold_reason'] = v.reject_hold_reason
            if v.reject_saw_no_text:
                ad['reviewer_saw_no_text'] = True
        elif ad.get(PATTERN_OPEN_EDGE):
            # Nothing outranks the reject: drop the validator's hold with it.
            clear_open_edge_hold(ad)
    elif v.verdict == 'resurrect':
        ad['was_cut'] = True
        ad['source'] = 'reviewer'
    return extra_holds


def _closest_unclaimed_marker(markers, start, end, claimed):
    """The marker nearest [start, end] within bounds tolerance that no verdict
    has claimed yet. Two snapped twins sit inside one tolerance window, so the
    first match is not necessarily the right one."""
    matches = [m for m in markers
               if id(m) not in claimed
               and spans_match(m.get('start'), m.get('end'), start, end)]
    if not matches:
        return None
    return min(matches, key=lambda m: (abs(m['start'] - start)
                                       + abs(m['end'] - end)))


def _merge_reviewer_result(result, all_ads_with_validation):
    """Apply reviewer verdicts to the master ad list and append any newly
    resurrected ads. Mutates ``all_ads_with_validation`` in place.
    """
    # Index by (start, end) so the verdict loop is O(V), not O(V*N).
    master_by_key = {(a.get('start'), a.get('end')): a for a in all_ads_with_validation}
    claimed = set()
    pairs = []
    unmatched = []
    # Exact keys first whatever the verdict order: a tolerance-only verdict
    # sits in the same window and would take the marker an exact key owns.
    for v in result.verdicts:
        ad = master_by_key.get((v.original_start, v.original_end))
        if ad is None or id(ad) in claimed:
            unmatched.append(v)
            continue
        claimed.add(id(ad))
        pairs.append((v, ad))
    for v in unmatched:
        # A boundary snap between the review call and here shifts the key by a
        # fraction of a second; matching on tolerance keeps the verdict (a
        # reject hold especially) attached to its marker.
        ad = _closest_unclaimed_marker(
            all_ads_with_validation, v.original_start, v.original_end, claimed)
        if ad is None:
            continue
        claimed.add(id(ad))
        pairs.append((v, ad))

    # Applied only once every claim is settled: an adjust verdict moves a
    # marker's bounds, and the tolerance pass reads those bounds live.
    overruled_holds = [hold for v, ad in pairs for hold in _apply_reviewer_verdict_to_ad(ad, v)]
    all_ads_with_validation.extend(overruled_holds)

    for ad in result.resurrected:
        key = (ad.get('start'), ad.get('end'))
        if key not in master_by_key:
            all_ads_with_validation.append(ad)
            master_by_key[key] = ad


def _settle_open_edge_cuts(reviewed, candidates):
    """Release each reviewed one-edge marker whose span reached the minimum ad length; the rest stay held.

    Runs after the verdicts moved the master markers, and returns the released masters as cuts.
    """
    cuts, claimed = [], set()
    for ad in reviewed:
        master = _closest_unclaimed_marker(candidates, ad['start'], ad['end'], claimed)
        if master is None:
            continue
        claimed.add(id(master))
        if settle_open_edge(master):
            cuts.append(master)
    return cuts


def _pass1_user_rejects(fp_corrections, trim_ranges):
    """User FP rejections plus saved trim exclusions, original time."""
    return [*false_positive_barriers(fp_corrections), *trim_ranges]


def _run_ad_reviewer(slug, episode_id, podcast_id, ads_to_remove,
                     all_ads_with_validation, segments, podcast_name,
                     episode_title, episode_description, podcast_description,
                     min_cut_confidence, pass_num, pass_model, pass_provider=None,
                     audio_analysis=None, cue_gate_enabled=False,
                     segment_actions=None, keep_ads=(), user_rejects=(),
                     detection_notes=None, audio_path=None):
    """Run the LLM ad reviewer over the cut list and resurrection-eligible rejects.

    Returns updated ``(ads_to_remove, all_ads_with_validation)``.
    ``keep_ads`` and ``user_rejects`` are hard barriers the reviewer may not cross.
    ``audio_path`` is the original audio the reviewer cuts audio clips from when that switch is on.
    A reviewer failure holds unsupported cuts as reviewer_failed; skips entirely
    when ``enable_ad_review`` is false.

    ``cue_gate_enabled``: suppresses resurrection, since a resurrected non-held
    reject would become a cue-less auto-cut, violating the gate.
    """
    clear_fallback(episode_id, PASS_REVIEWER_1 if pass_num == 1 else PASS_REVIEWER_2)

    if not _reviewer_will_run(db, pass_num, slug, episode_id):
        return ads_to_remove, all_ads_with_validation

    if cue_gate_enabled:
        eligible = []
        # Held for good: settling would cut it, and the cue gate rule runs after the hold.
        open_edge = []
    else:
        eligible = split_resurrection_pool(
            all_ads_with_validation, ads_to_remove, min_cut_confidence
        )
        open_edge = split_open_edge_pool(all_ads_with_validation)
    if not ads_to_remove and not eligible and not open_edge:
        return ads_to_remove, all_ads_with_validation

    common._publish_status('update_job_stage', slug, episode_id,
                    f"pass{pass_num}:reviewing", 75)

    audio_logger.info(
        f"[{slug}:{episode_id}] Reviewer pass {pass_num}: "
        f"{len(ads_to_remove)} accepted + {len(eligible)} resurrection-eligible"
        f" + {len(open_edge)} open-edge"
    )

    reviewer = _build_reviewer(db, ad_detector)
    episode_meta = _build_episode_meta(
        slug, episode_id, podcast_id, podcast_name,
        episode_title, podcast_description, episode_description,
        audio_analysis=audio_analysis,
        effective_category_actions=segment_actions,
        hard_barriers=[*keep_ads, *user_rejects],
        min_cut_confidence=min_cut_confidence,
        protected_spans=_labelled_protected_spans(keep_ads, user_rejects),
        detection_notes=detection_notes,
    )
    result = reviewer.review(
        accepted_ads=ads_to_remove,
        open_edge_ads=open_edge,
        resurrection_eligible=eligible,
        segments=segments,
        episode_meta=episode_meta,
        pass_num=pass_num,
        pass_model=pass_model,
        pass_provider=pass_provider,
        original_audio_path=audio_path,
    )

    new_ads_to_remove = list(result.accepted_after_review)

    # Merge reviewer fields into the master list (in-place), and pull in any
    # resurrected ads that weren't there before. Index by (start, end) so the
    # verdict loop is O(V), not O(V*N).
    _merge_reviewer_result(result, all_ads_with_validation)
    new_ads_to_remove += _settle_open_edge_cuts(result.open_edge_reviewed, open_edge)

    _log_reviewer_verdicts(slug, episode_id, pass_num, result.verdicts)

    # Persist the reviewer's mutations. The downstream save in process_episode
    # is gated on v_ads_for_ui being non-empty, so a pass-2 reviewer that
    # rejects everything will skip that save and lose pass-1 reviewer fields.
    storage.save_combined_ads(slug, episode_id, all_ads_with_validation)

    return new_ads_to_remove, all_ads_with_validation
