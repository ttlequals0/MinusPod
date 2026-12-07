import { createHash } from 'node:crypto';

const API_PREFIX = '/api/v1';

// Mirrors frontend/src/demo/fixtures.ts fixtureKey.
export function fixtureKey(input) {
  const url = typeof input === 'string' ? new URL(input) : input;
  // tz only tells the live backend which zone to bucket days in; the snapshot has one answer per filter set.
  const entries = [...url.searchParams.entries()].filter(([name]) => name !== 'tz').sort(([an, av], [bn, bv]) =>
    an < bn ? -1 : an > bn ? 1 : av < bv ? -1 : av > bv ? 1 : 0);
  const qs = new URLSearchParams(entries).toString();
  const p = url.pathname;
  return (p.startsWith(API_PREFIX) ? p.slice(API_PREFIX.length) : p) + (qs ? `?${qs}` : '');
}

export function fileFor(key) {
  return createHash('sha1').update(key).digest('hex') + '.json';
}
