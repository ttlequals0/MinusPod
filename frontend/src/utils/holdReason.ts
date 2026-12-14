import type { HoldReason } from '../api/detections';

export const HOLD_REASON_LABELS: Record<HoldReason, string> = {
  max_duration: 'Over max duration',
  no_cue_evidence: 'No cue evidence',
  no_splice_evidence: 'No splice evidence',
  uncorroborated_tail: 'Uncorroborated tail',
  reviewer_contradiction: 'Reviewer contradiction',
  reviewer_boundary_conflict: 'Reviewer boundary conflict',
  reviewer_inconclusive_bounds: 'Unverified bounds',
  reviewer_failed: 'Reviewer unavailable',
  reviewer_reject_conflict: 'Reviewer reject conflict',
  estimated_pattern_bounds: 'Unverified pattern bounds',
  verification_miss: 'Verification catch',
  verification_kept_conflict: 'Verification kept conflict',
  differential_uncorroborated: 'Differential hold',
  large_vad_gap_extension: 'VAD extension limit',
  cue_template_unproven: 'Unproven cue',
  cue_low_confidence: 'Low-confidence cue',
  no_transcript_evidence: 'No ad language in transcript',
  transcript_differential_unreviewed: 'Upstream transcript omits this span',
  transcript_loop: 'Whisper repetition loop',
  confirm_audio_changed: 'Audio changed since confirm',
  high_cut_share: 'Large share of episode',
};

// Tooltip text for each hold reason.
export const HOLD_REASON_TITLES: Record<HoldReason, string> = {
  max_duration: "Exceeds the feed's max ad duration",
  no_cue_evidence: 'No audio-cue evidence',
  no_splice_evidence: 'No splice artifact found at either edge',
  uncorroborated_tail: 'Trailing ad with no audio evidence to back it',
  reviewer_contradiction: 'The reviewer disagreed with the detected boundaries',
  reviewer_boundary_conflict: 'The reviewer proposed a boundary that crosses protected ad evidence',
  reviewer_inconclusive_bounds: 'The reviewer could not verify both cut boundaries',
  reviewer_failed: 'Reviewer unreachable, and no independent evidence backs the bounds',
  reviewer_reject_conflict: 'The reviewer rejected a span that carries measured ad evidence',
  estimated_pattern_bounds: 'Text-pattern bounds are estimated and lie outside the measured ad bounds',
  verification_miss: 'Found only by the verification pass, held for a second opinion',
  verification_kept_conflict: 'A verification-pass catch overlaps audio the category settings keep',
  differential_uncorroborated: 'Audio differs across fetches with no corroborating signal',
  large_vad_gap_extension: 'Untranscribed audio exceeded the adjacency-only extension limit',
  cue_template_unproven: "This cue template hasn't cut a confirmed ad yet",
  cue_low_confidence: 'The cue match fell below the cut-confidence threshold',
  no_transcript_evidence: "No sponsor, link, promo code or ad phrase in this span's transcript",
  transcript_differential_unreviewed: 'Missing from the upstream transcript, and no other detector confirmed it is an ad.',
  transcript_loop: 'The transcript loops here, so it cannot show whether this span is an ad.',
  confirm_audio_changed: 'You confirmed this ad against an earlier download, and the audio has changed since',
  high_cut_share: 'These cuts have no supporting evidence and together would remove more of the episode than the configured limit.',
};

// A reason string the UI does not know yet (a newer backend) still gets a
// readable label rather than an empty badge.
export function holdReasonLabel(reason?: string | null): string {
  if (!reason) return 'Held';
  const known = (HOLD_REASON_LABELS as Record<string, string | undefined>)[reason];
  if (known) return known;
  const spaced = reason.replace(/_/g, ' ').trim();
  return spaced ? spaced.charAt(0).toUpperCase() + spaced.slice(1) : 'Held';
}

export function holdReasonTitle(reason?: string | null): string {
  if (!reason) return 'Held for manual review';
  return (HOLD_REASON_TITLES as Record<string, string | undefined>)[reason] ?? 'Held for manual review';
}

// Note on a detection that processing closed instead of holding it for review.
export function autoClosedNote(reason?: string | null): string {
  return reason ? `Closed automatically: ${holdReasonLabel(reason)}` : 'Closed automatically';
}
