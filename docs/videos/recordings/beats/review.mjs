// Review queue video: a held detection is checked on the waveform, confirmed, and the episode is recut.
// Targets: review.feed (slug with a held marker in its queue), review.heldEpisode (episode id with a held marker),
// and optional review.afterEpisode ("slug/id" of a completed episode for the after beat).
// Write calls on confirm are mocked in-page so the live instance is unchanged.
import { sleep, smoothScroll, jumpTo, waitForWaveform, episodeUrl } from '../helpers.mjs';
const ep = (T) => `/feeds/${T.review.feed}/episodes/${T.review.heldEpisode}`;
const afterEp = (T) => (T.review.afterEpisode ? episodeUrl(T.review.afterEpisode) : T.demo?.adsEpisode ? episodeUrl(T.demo.adsEpisode) : ep(T));
const prepHeld = (p) => jumpTo(p, p.getByText(/^Held for review \(/i).first(), 150);
const openModal = async (p) => { await p.getByTestId('open-editor-held-0').click(); await p.getByRole('dialog').waitFor(); await waitForWaveform(p); await sleep(400); };
const reply = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

async function mockConfirm(p) {
  let confirmed = false;
  await p.route(/\/api\/v1\//, (route) => {
    const m = route.request().method();
    if (m === 'GET' || m === 'HEAD') return route.fallback();
    if (m === 'POST' && /\/corrections(\?.*)?$/.test(route.request().url())) {
      confirmed = true;
      const body = route.request().postDataJSON() || {};
      return reply(route, {
        recut_pending: true,
        message: 'Confirmed and queued for recut',
        marker: { start: body.start ?? 0, end: body.end ?? 60, approved: true, was_cut: true, hold_reason: null },
      });
    }
    return route.abort('blockedbyclient');
  });
  await p.route(/\/api\/v1\/feeds\/[^/]+\/episodes\/[^/?]+(\?.*)?$/, async (route) => {
    if (route.request().method() !== 'GET' || !confirmed) return route.fallback();
    const res = await route.fetch(); const body = await res.json();
    const held = Array.isArray(body.pendingReviewMarkers) ? body.pendingReviewMarkers : [];
    if (held.length) {
      const [first, ...rest] = held;
      body.pendingReviewMarkers = rest;
      body.adMarkers = [...(body.adMarkers || []), { ...first, approved: true, was_cut: true, hold_reason: null }];
    }
    return reply(route, body);
  });
}

export const BEATS = {
  queue: { dev: 'phone', url: '/patterns?tab=ad-review',
    prep: async (p, T) => { const f = p.locator('#ad-review-feed'); await f.waitFor(); await sleep(800); await f.selectOption(T.review.feed); await sleep(1800); await p.evaluate(() => window.scrollTo(0, 0)); },
    run: async (p) => { await sleep(900); await smoothScroll(p, 1700, 5200); await sleep(700); } },
  held: { dev: 'laptop', url: ep,
    prep: prepHeld,
    run: async (p) => { await sleep(6000); } },
  modal: { dev: 'laptop', url: ep,
    prep: prepHeld,
    run: async (p) => { await sleep(900); await openModal(p); await sleep(1800); await p.keyboard.press('Space'); await sleep(7500); await p.keyboard.press('Space'); await sleep(600); } },
  confirm: { dev: 'laptop', url: ep,
    mock: mockConfirm,
    prep: async (p) => { await prepHeld(p); await openModal(p); await sleep(800); },
    run: async (p) => { await sleep(1200); await p.getByRole('dialog').getByRole('button', { name: /^Confirm$/ }).click(); await sleep(6000); } },
  after: { dev: 'laptop', url: afterEp,
    prep: (p) => jumpTo(p, p.getByText(/^Detected ads \(/i).first(), 150),
    run: async (p) => { await sleep(2500); const seg = p.getByRole('button', { name: /\d+ segments/ }).first(); if (await seg.count()) { await seg.click(); await sleep(4500); } else await sleep(3500); } },
};
