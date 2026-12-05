import { describe, expect, it } from 'vitest';
import { changelogHref, parseChangelogLink } from './changelogLinks';

describe('changelogHref', () => {
  it.each([
    ['docs/how-it-works.md', 'https://docs.minuspod.app/how-it-works/'],
    ['docs/how-it-works.md#segment-categories', 'https://docs.minuspod.app/how-it-works/#segment-categories'],
    ['docs/podcasting-2.0.md', null],
    ['https://example.com/a?b=1#c', 'https://example.com/a?b=1#c'],
    ['http://example.com/', 'http://example.com/'],
    ['javascript:alert(1)', null],
    ['JAVASCRIPT:alert(1)', null],
    ['data:text/html,<b>x</b>', null],
    ['//example.com/x', null],
    ['docs/../etc.md', null],
    ['docs/x.md#a b', null],
    ['README.md', null],
    ['', null],
  ])('maps %s', (target, expected) => {
    expect(changelogHref(target)).toBe(expected);
  });
});

describe('parseChangelogLink', () => {
  it('returns the label and href of a docs link', () => {
    expect(parseChangelogLink('[How it works](docs/how-it-works.md#x)'))
      .toEqual({ label: 'How it works', href: 'https://docs.minuspod.app/how-it-works/#x' });
  });
  it('refuses unsafe and unknown targets', () => {
    expect(parseChangelogLink('[x](javascript:alert(1))')).toBeNull();
    expect(parseChangelogLink('[x](data:text/html,hi)')).toBeNull();
    expect(parseChangelogLink('[x](notes.md)')).toBeNull();
  });
});
