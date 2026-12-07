import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  getAudioMatchingStats, getCleanupStats, getEpisodeCostStats, getLedgerFilterOptions,
  getLlmStats, getModelUsageStats, getStatsByDay, getSystemOneStats,
} from './stats';

// CI runs in UTC, where a hard-coded 'UTC' would pass too. Pin a zone so the browser's zone is what is sent.
const ORIGINAL_ZONE = process.env.TZ;
process.env.TZ = 'Europe/Stockholm';
afterAll(() => {
  if (ORIGINAL_ZONE === undefined) delete process.env.TZ; else process.env.TZ = ORIGINAL_ZONE;
});

describe('stats calls send the browser time zone', () => {
  let fetchMock: ReturnType<typeof vi.fn>;
  const zone = 'Europe/Stockholm';
  const urlOf = (call = 0) => new URL(String(fetchMock.mock.calls[call][0]), 'http://x');

  beforeEach(() => {
    fetchMock = vi.fn().mockImplementation(async () => new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
  });
  afterEach(() => vi.unstubAllGlobals());

  it('always sends tz on /stats/by-day, next to the podcast filter', async () => {
    await getStatsByDay();
    expect(urlOf().pathname).toBe('/api/v1/stats/by-day');
    expect(urlOf().searchParams.get('tz')).toBe(zone);
    await getStatsByDay('my-show');
    expect(urlOf(1).searchParams.get('podcast_slug')).toBe('my-show');
    expect(urlOf(1).searchParams.get('tz')).toBe(zone);
  });

  it.each([
    ['model-usage', () => getModelUsageStats({ from: '2026-01-01', to: '2026-01-31' })],
    ['episode-costs', () => getEpisodeCostStats({ from: '2026-01-01', to: '2026-01-31' })],
    ['systemone', () => getSystemOneStats({ from: '2026-01-01', to: '2026-01-31' })],
    ['llm', () => getLlmStats({ from: '2026-01-01', to: '2026-01-31' })],
    ['cleanup', () => getCleanupStats({ from: '2026-01-01', to: '2026-01-31' })],
    ['ledger-filter-options', () => getLedgerFilterOptions({ from: '2026-01-01', to: '2026-01-31' })],
    ['audio-matching', () => getAudioMatchingStats({ from: '2026-01-01', to: '2026-01-31' })],
  ])('sends tz with the from/to filters on /stats/%s', async (name, call) => {
    await call();
    const url = urlOf();
    expect(url.pathname).toBe(`/api/v1/stats/${name}`);
    expect(url.searchParams.get('from')).toBe('2026-01-01');
    expect(url.searchParams.get('to')).toBe('2026-01-31');
    expect(url.searchParams.get('tz')).toBe(zone);
  });

  it('leaves tz off a request that carries no day filter', async () => {
    await getLlmStats({ podcastSlug: 'a' });
    expect(urlOf().searchParams.has('tz')).toBe(false);
  });
});
