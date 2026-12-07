import { describe, expect, it } from 'vitest';
import { serverSide } from './contractVersion';

describe('serverSide', () => {
  it.each([
    ['0.16.0', '0.15.0', 'newer'],
    ['0.14.0', '0.15.0', 'older'],
    ['1.0.0', '0.15.0', 'newer'],
    ['0.9.0', '0.15.0', 'older'],
    ['0.15.0', '0.15.0', null],
    ['latest', '0.15.0', null],
    ['0.15', '0.15.0', null],
    ['0.16.0', 'x', null],
  ])('%s against %s is %s', (server, pinned, expected) => {
    expect(serverSide(server, pinned)).toBe(expected);
  });

  // The notice only renders while writes are paused, so these are the cases the backend pauses on.
  it.each([
    ['0.15.9', '0.16.0', 'older'],
    ['0.9.0', '0.16.0', 'older'],
    ['0.17.0', '1.0.0', 'older'],
    ['1.0.0', '0.16.0', 'newer'],
  ])('pause case %s against %s is %s', (server, pinned, expected) => {
    expect(serverSide(server, pinned)).toBe(expected);
  });
});
