import type { Page } from '@playwright/test';

// Silent mono 8 kHz 8-bit WAV so the audio element reports a real duration.
export function silentWav(seconds: number): Buffer {
  const rate = 8000;
  const data = Buffer.alloc(seconds * rate, 128);
  const h = Buffer.alloc(44);
  h.write('RIFF', 0); h.writeUInt32LE(36 + data.length, 4); h.write('WAVEfmt ', 8);
  h.writeUInt32LE(16, 16); h.writeUInt16LE(1, 20); h.writeUInt16LE(1, 22);
  h.writeUInt32LE(rate, 24); h.writeUInt32LE(rate, 28); h.writeUInt16LE(1, 32); h.writeUInt16LE(8, 34);
  h.write('data', 36); h.writeUInt32LE(data.length, 40);
  return Buffer.concat([h, data]);
}

// Serve every matching audio URL as a silent WAV so the player never hits the network or shows its error alert.
export async function mockEpisodeAudio(page: Page, urlGlobs: string | string[], seconds = 60) {
  const wav = silentWav(seconds);
  for (const glob of [urlGlobs].flat()) {
    await page.route(glob, (route) => {
      // Honour Range so the element can seek.
      const m = /bytes=(\d+)-(\d*)/.exec(route.request().headers().range ?? '');
      if (!m) return route.fulfill({ contentType: 'audio/wav', headers: { 'accept-ranges': 'bytes' }, body: wav });
      const start = Number(m[1]);
      const end = m[2] ? Number(m[2]) : wav.length - 1;
      return route.fulfill({
        status: 206,
        contentType: 'audio/wav',
        headers: { 'accept-ranges': 'bytes', 'content-range': `bytes ${start}-${end}/${wav.length}` },
        body: wav.subarray(start, end + 1),
      });
    });
  }
}
