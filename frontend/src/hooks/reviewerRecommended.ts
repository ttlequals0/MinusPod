import { LLM_PROVIDERS } from '../api/types';
import type { Settings } from '../api/types';
import { isLlmEnabled } from './useLlmEnabled';
import { isSystemOneRoute } from '../pages/settings/systemoneWarnings';

// An LLM is configured and the primary route is one the reviewer can run on.
export function reviewerCanRun(settings: Settings | undefined): settings is Settings {
  if (!settings || !isLlmEnabled(settings)) return false;
  const provider = settings.llmProvider?.value ?? '';
  if (provider === LLM_PROVIDERS.NONE || isSystemOneRoute(provider, '')) return false;
  return !settings.reviewerNeedsLlm;
}

export function shouldRecommendReviewer(settings: Settings | undefined): boolean {
  return reviewerCanRun(settings) && settings.enableAdReview?.value === false;
}
