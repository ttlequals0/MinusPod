export const DOCS_URL = 'https://minuspod.app/docs';
export const CULVERT_DOCS_URL = 'https://minuspod.app/docs/culvert/';
export const CULVERT_ACCEPTABLE_USE_URL = 'https://github.com/ttlequals0/Culvert/blob/main/docs/acceptable-use.md';
export const CULVERT_PRIVACY_URL = 'https://github.com/ttlequals0/Culvert/blob/main/docs/privacy.md';

export type PhonePlatform = 'ios' | 'android';

// Same schemes as the Mac pairing page: podcast:// opens Apple Podcasts, pcast:// is the Android convention.
export function subscribeLink(platform: PhonePlatform, remoteFeedUrl: string): string {
  return (platform === 'ios' ? 'podcast://' : 'pcast://') + remoteFeedUrl.replace(/^https?:\/\//, '');
}
