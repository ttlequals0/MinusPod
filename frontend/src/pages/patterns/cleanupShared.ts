import { ApiError } from '../../api/client';
import type { CleanupStatus } from '../../api/patternCleanup';
import { tint } from '../../components/badgeStyles';

export const PAGE_SIZE = 200;

export const STATUS_BADGE: Record<Exclude<CleanupStatus, 'pending'>, [string, string]> = {
  approved: ['Approved', tint.success],
  rejected: ['Rejected', tint.secondary],
  undone: ['Undone', tint.neutral],
};

export function isStaleSuggestion(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409 && err.message === 'stale_suggestion';
}
