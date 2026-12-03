import { ApiError } from '../../api/client';

export const PAGE_SIZE = 200;

export function isStaleSuggestion(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409 && err.message === 'stale_suggestion';
}
