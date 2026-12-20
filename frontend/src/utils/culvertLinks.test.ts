import { describe, expect, it } from 'vitest';
import { isManualFollow, subscribeLink } from './culvertLinks';

describe('subscribeLink', () => {
  const https = 'https://relay.example.com/t/example-podcast/feed.xml?key=abc123';
  const http = 'http://relay.example.com/f?key=k';

  it('keeps https on Android by nesting the full address after pcast://', () => {
    expect(subscribeLink('android', https)).toBe(`pcast://${https}`);
  });

  it('gives iOS no deep link for an https address', () => {
    expect(subscribeLink('ios', https)).toBe(https);
    expect(isManualFollow('ios', https)).toBe(true);
    expect(isManualFollow('android', https)).toBe(false);
  });

  it('leaves http addresses as before', () => {
    expect(subscribeLink('ios', http)).toBe('podcast://relay.example.com/f?key=k');
    expect(subscribeLink('android', http)).toBe('pcast://relay.example.com/f?key=k');
    expect(isManualFollow('ios', http)).toBe(false);
  });
});
