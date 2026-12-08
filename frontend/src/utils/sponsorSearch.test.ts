import { describe, expect, it } from 'vitest';
import { foldLookAlikes, sponsorNameMatch } from './sponsorSearch';

describe('foldLookAlikes', () => {
  it('folds i, I, 1 and | to l and lowercases', () => expect(foldLookAlikes('Ink|1')).toBe('lnkll'));
});

describe('sponsorNameMatch', () => {
  it.each([
    ['Acme', 'acme', 'exact'],
    ['Acmeco', 'acme', 'prefix'],
    ['Big Acme', 'acme', 'contains'],
    ['Example Co', 'acme', null],
    ['Ink', 'lnk', 'exact'],
    ['Ink', '1nk', 'exact'],
    ['Ink', '|nk', 'exact'],
    ['Ink', 'ink', 'exact'],
    ['Inkwell', 'lnk', 'prefix'],
    ['Example Ltd', '1', null],
    ['Example Ltd', '|', null],
    ['Studio 1', '1', 'contains'],
  ])('%s against %s is %s', (name, query, expected) => {
    expect(sponsorNameMatch(name, query)).toBe(expected);
  });
});
