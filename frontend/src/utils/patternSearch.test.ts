import { describe, expect, it } from 'vitest';
import { patternSearchRank } from './patternSearch';

const p = (over: Record<string, unknown>) => ({
  id: 500, sponsor: null, text_template: null, network_id: null, dai_platform: null, podcast_id: null, ...over,
}) as Parameters<typeof patternSearchRank>[0];

describe('patternSearchRank', () => {
  it.each([
    ['exact sponsor', { sponsor: 'Acme' }, 'acme', 0],
    ['sponsor prefix', { sponsor: 'Acmeco' }, 'acme', 1],
    ['sponsor substring', { sponsor: 'Big Acme' }, 'acme', 2],
    ['text only', { sponsor: 'Example Co', text_template: 'an acme ad' }, 'acme', 3],
    ['network', { network_id: 'acmenet' }, 'acme', 3],
    ['platform', { dai_platform: 'acmeplat' }, 'acme', 3],
    ['podcast', { podcast_id: 'acme-show' }, 'acme', 3],
    ['look-alike sponsor', { sponsor: 'Ink' }, 'lnk', 0],
    ['look-alike not applied to text', { text_template: 'Ink is here' }, 'lnk', null],
    ['exact id', { id: 42 }, '42', 0],
    ['id substring', { id: 142 }, '42', 3],
    ['null sponsor, no match', {}, 'zzz', null],
  ])('%s', (_name, over, query, expected) => {
    expect(patternSearchRank(p(over), query)).toBe(expected);
  });
});
