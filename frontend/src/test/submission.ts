import type { SubmissionBody } from '../api/patterns';

// A readiness submission entry whose base is the body's own sponsor, aliases (no override applied).
export function submissionEntry<T extends string>(id: number, tier: T, body: SubmissionBody) {
  return {
    id,
    tier,
    body,
    base: { sponsor: body.sponsor ?? '', aliases: body.sponsor_aliases ?? [] },
  };
}
