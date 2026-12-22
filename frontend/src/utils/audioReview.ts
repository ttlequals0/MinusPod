import type { AudioReview, AudioReviewFailReason } from '../api/types';

const FAILED_REASONS: Record<AudioReviewFailReason, string> = {
  extract_failed: 'the audio clip could not be cut',
  rejected_at_runtime: 'the provider refused the audio',
  provider_error: 'the provider returned an error',
  unparseable_response: 'the provider answer could not be read',
};

// Note for a segment whose audio review failed; null when audio was used or not attempted.
export function audioReviewNote(review?: AudioReview | null): string | null {
  if (review?.state !== 'failed') return null;
  const why = review.reason ? FAILED_REASONS[review.reason as AudioReviewFailReason] : undefined;
  return `Audio review failed${why ? `: ${why}` : ''}. The text-only review was used.`;
}
