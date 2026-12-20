import { describe, expect, it } from 'vitest';
import { subscribeLink } from './culvertLinks';

describe('subscribeLink', () => {
  const url = 'https://relay.example.com/t/example-podcast/feed.xml?key=abc123';

  it('uses podcast:// for iOS and pcast:// for Android, without the https scheme', () => {
    expect(subscribeLink('ios', url)).toBe('podcast://relay.example.com/t/example-podcast/feed.xml?key=abc123');
    expect(subscribeLink('android', url)).toBe('pcast://relay.example.com/t/example-podcast/feed.xml?key=abc123');
  });

  it('strips an http scheme the same way and keeps the key', () => {
    expect(subscribeLink('ios', 'http://relay.example.com/f?key=k')).toBe('podcast://relay.example.com/f?key=k');
  });
});
