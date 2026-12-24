import { describe, it, expect } from 'vitest';
import { feedHasUpstream } from './feedTitle';

describe('feedHasUpstream', () => {
  it('returns true for subscribed and ordinary YouTube feeds', () => {
    expect(feedHasUpstream({ feedType: 'subscribed' })).toBe(true);
    expect(feedHasUpstream({ feedType: 'youtube', youtubeSourceKind: 'channel' })).toBe(true);
    expect(feedHasUpstream({ feedType: 'youtube', youtubeSourceKind: 'playlist' })).toBe(true);
    expect(feedHasUpstream({ feedType: 'youtube', youtubeSourceKind: 'video' })).toBe(true);
  });

  it('returns false for local, recents, and one-offs feeds', () => {
    expect(feedHasUpstream({ feedType: 'local' })).toBe(false);
    expect(feedHasUpstream({ feedType: 'recents' })).toBe(false);
    expect(feedHasUpstream({ feedType: 'youtube', youtubeSourceKind: 'oneoff' })).toBe(false);
  });
});
