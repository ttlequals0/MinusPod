import { describe, expect, it } from 'vitest';
import { downloadsHistoryPath } from './downloadsPath';

describe('downloadsHistoryPath', () => {
  it('opens the Downloads tab with no filters', () => {
    expect(downloadsHistoryPath({})).toBe('/history?tab=downloads');
  });

  it('carries each filter under the param name the tab reads', () => {
    expect(downloadsHistoryPath({ subscriber: 'k1', since: '2026-01-01', until: '2026-01-31' }))
      .toBe('/history?tab=downloads&subscriber=k1&since=2026-01-01&until=2026-01-31');
    expect(downloadsHistoryPath({ podcast: 'example-podcast' })).toBe('/history?tab=downloads&podcast=example-podcast');
  });

  it('drops empty filters and encodes values', () => {
    expect(downloadsHistoryPath({ podcast: '', subscriber: 'a b&c' })).toBe('/history?tab=downloads&subscriber=a+b%26c');
  });
});
