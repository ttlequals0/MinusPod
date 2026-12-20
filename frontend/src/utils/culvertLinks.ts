export const DOCS_URL = 'https://minuspod.app/docs';
export const CULVERT_DOCS_URL = 'https://minuspod.app/docs/culvert/';
export const CULVERT_ACCEPTABLE_USE_URL = 'https://github.com/ttlequals0/Culvert/blob/main/docs/acceptable-use.md';
export const CULVERT_PRIVACY_URL = 'https://github.com/ttlequals0/Culvert/blob/main/docs/privacy.md';

export type PhonePlatform = 'ios' | 'android';

// Keep in step with feedRow() in src/main_app/pair_page/pair.js.
// Apple Podcasts rewrites podcast:// to http, so an https address gets no iOS deep link.
export function isManualFollow(platform: PhonePlatform, remoteFeedUrl: string): boolean {
  return platform === 'ios' && /^https:\/\//i.test(remoteFeedUrl);
}

// pcast://https://host keeps https on Android; a bare pcast://host is fetched over http.
export function subscribeLink(platform: PhonePlatform, remoteFeedUrl: string): string {
  if (isManualFollow(platform, remoteFeedUrl)) return remoteFeedUrl;
  const scheme = platform === 'ios' ? 'podcast://' : 'pcast://';
  return /^https:\/\//i.test(remoteFeedUrl) ? scheme + remoteFeedUrl : scheme + remoteFeedUrl.replace(/^http:\/\//i, '');
}
