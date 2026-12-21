import { describe, expect, it } from 'vitest';
import { addPageLink, isManualFollow, subscribeLink } from './culvertLinks';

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

describe('addPageLink', () => {
  it('puts the unencoded remote address after the relay origin', () => {
    const url = 'https://relay.example.com/r/abc123/example-podcast?key=abc123';
    expect(addPageLink(url)).toBe(`https://relay.example.com/add#${url}`);
  });

  it('keeps a port in the origin', () => {
    expect(addPageLink('https://relay.example.com:8443/r/abc123/f?key=k')).toBe('https://relay.example.com:8443/add#https://relay.example.com:8443/r/abc123/f?key=k');
  });

  it('is null for http and for junk', () => {
    expect(addPageLink('http://relay.example.com/f?key=k')).toBeNull();
    expect(addPageLink('https://')).toBeNull();
  });
});
