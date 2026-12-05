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
});
