// AdSieve video. Shoot order: settings (laptop), cards (phone), share (laptop), stats (phone). Targets: adsieve.sharePattern (id of a learned pattern with a clean single-sponsor read, on a subscribed feed that has a source GUID) and adsieve.shareSearch (text that finds it).
// Every write (vote, protect, submit) is answered in the page; the readiness POST is read-only on the server and goes through with a placeholder Show ID. A catch-all aborts any other non-GET /api/v1 request.
import { sleep, smoothScroll, jumpTo, openSection, watchMasks } from '../helpers.mjs';
const api = (path) => new RegExp(`/api/v1${path}(\\?.*)?$`);
const reply = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
const FAKE_ID = 'a1b2c3d4'.repeat(8);  // same shape as the 64 hex digit public ID
const FAKE_GUID = 'a1b2c3d4-e5f6-4a1b-8c2d-a1b2c3d4e5f6';
const mark = (name, t0) => console.log(`mark ${name} ${((Date.now() - t0) / 1000).toFixed(1)}`);
const NOW = () => new Date().toISOString();

// Rewrites the visible public ID to a placeholder before paint.
const MASK_ID = (fake) => {
  const fix = () => document.querySelectorAll('[data-testid="public-submitter-id"]').forEach((e) => { if (e.textContent.trim() !== fake) e.textContent = fake; });
  new MutationObserver(fix).observe(document, { childList: true, subtree: true, characterData: true });
};

// Catch-all first (lowest priority), so a write nobody mocked is aborted and logged, never sent.
async function guardWrites(p) {
  await p.addInitScript(MASK_ID, FAKE_ID);
  await p.route(/\/api\/v1\//, (route) => {
    const m = route.request().method();
    if (m === 'GET' || m === 'HEAD') return route.fallback();
    console.log(`BLOCKED ${m} ${new URL(route.request().url()).pathname}`);
    return route.abort('blockedbyclient');
  });
}
const logMock = (route) => { console.log(`mocked ${route.request().method()} ${new URL(route.request().url()).pathname}`); };

// The excluded-show filter does not run on a body fetched here, so apply it again.
const excluded = (T) => new RegExp((T.excludeShows || ['^$']).join('|'), 'i');
const mentions = (re) => (v) => (typeof v === 'string' ? re.test(v) : v && typeof v === 'object' ? Object.values(v).some(mentions(re)) : false);

// Vote and protect state kept in the page and laid over the real pattern list.
async function mockCards(p, T) {
  await guardWrites(p);
  const st = { votes: new Map(), prot: new Set(), seen: new Map() };
  const hit = mentions(excluded(T));
  const overlay = (x) => { st.seen.set(x.id, x); return { ...x, ...(st.votes.has(x.id) ? { community_vote: st.votes.get(x.id), community_vote_at: NOW() } : {}), ...(st.prot.has(x.id) ? { protected_from_sync: 1 } : {}) }; };
  await p.route(api('/patterns'), async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const res = await route.fetch(); const body = await res.json();
    if (Array.isArray(body.patterns)) body.patterns = body.patterns.filter((x) => !hit(x)).map(overlay);
    return reply(route, body);
  });
  await p.route(api('/patterns/\\d+/vote'), (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    logMock(route);
    const id = Number(new URL(route.request().url()).pathname.split('/').at(-2)), { vote } = route.request().postDataJSON();
    if (vote === 'undo') st.votes.delete(id); else st.votes.set(id, vote);
    return reply(route, overlay(st.seen.get(id) || { id }));
  });
  await p.route(api('/patterns/\\d+/protect'), (route) => {
    const m = route.request().method(); if (m !== 'POST' && m !== 'DELETE') return route.fallback();
    logMock(route);
    const id = Number(new URL(route.request().url()).pathname.split('/').at(-2));
    if (m === 'POST') st.prot.add(id); else st.prot.delete(id);
    return reply(route, { pattern_id: id, protected_from_sync: m === 'POST' ? 1 : 0 });
  });
}

// Readiness (read-only on the server, no outbound call) goes to the instance with the Show ID swapped for a placeholder; submit and outbox are mocked.
async function mockShare(p, T) {
  await guardWrites(p);
  const id = Number(T.adsieve.sharePattern);
  let polls = 0, tier = 'show';
  await p.route(api('/patterns/preview-export'), async (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    console.log(`passthrough POST ${new URL(route.request().url()).pathname} (readiness check, patched Show ID)`);
    const res = await route.fetch(); const body = await res.json();
    for (const sub of body.submissions || []) { if (sub.body.show_guid) sub.body.show_guid = FAKE_GUID; }
    return reply(route, body, res.status());
  });
  await p.route(api('/community-patterns/submit'), (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    logMock(route); tier = route.request().postDataJSON().items[0].tier;
    return reply(route, { items: [{ id, outboxId: 1, outcome: 'queued' }], held: null }, 202);
  });
  await p.route(api('/community-patterns/outbox'), (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    polls += 1;
    return reply(route, { items: [{ id: 1, kind: 'submit', patternId: id, status: polls < 2 ? 'sending' : 'done', result: polls < 2 ? null : { result: 'created', tier }, lastError: null, nextAttemptAt: null }] });
  });
}

export const BEATS = {
  // Looks only; the choice is shown, not changed.
  settings: { dev: 'laptop', url: '/settings',
    mock: guardWrites,
    prep: async (p) => { await openSection(p, /^AdSieve/, 100, { settings: true }); },
    run: async (p) => {
      await sleep(3200); await smoothScroll(p, 330, 2400); await sleep(2800); await smoothScroll(p, 300, 2400); await sleep(2600);
    } },
  // Mocked: POST /patterns/{id}/vote and POST|DELETE /patterns/{id}/protect, laid over the real AdSieve list.
  cards: { dev: 'phone', url: '/patterns',
    mock: mockCards,
    // Visiting the AdSieve list once off camera puts it in the query cache, so the filter change does not flash a skeleton.
    prep: async (p) => {
      await p.locator('#patterns-source').selectOption('community'); await p.getByTestId('pattern-card').first().waitFor(); await sleep(1500);
      await p.locator('#patterns-source').selectOption('all'); await p.getByTestId('pattern-card').first().getByText('Local', { exact: true }).waitFor(); await sleep(1500);
      await jumpTo(p, p.getByText('Source', { exact: true }).first(), 140);
    },
    run: async (p) => {
      const t0 = Date.now();
      await sleep(1800); mark('filter', t0);
      await p.locator('#patterns-source').selectOption('community'); await p.getByTestId('pattern-card').first().waitFor(); await sleep(1800);
      await smoothScroll(p, await p.getByTestId('pattern-card').first().evaluate((el) => el.getBoundingClientRect().top - 120), 1400); await sleep(2800);
      mark('badges', t0);
      const first = p.getByTestId('pattern-card').first();
      await first.getByRole('button', { name: /^Upvote/ }).click(); await p.mouse.move(2, 2);
      await first.getByRole('button', { name: /^Upvote/ }).and(p.locator('[aria-pressed="true"]')).waitFor({ timeout: 8000 }); await sleep(2400);
      mark('vote', t0);
      const second = p.getByTestId('pattern-card').nth(1);
      await smoothScroll(p, await second.evaluate((el) => el.getBoundingClientRect().top - 120), 1200); await sleep(800);
      await second.getByRole('button', { name: /^Downvote/ }).click(); await p.mouse.move(2, 2);
      const dlg = p.getByRole('dialog'); await dlg.waitFor(); await sleep(1500);
      await dlg.locator('select').selectOption('wrong_sponsor'); await sleep(2200);
      await dlg.getByRole('button', { name: 'Cancel' }).click(); await p.mouse.move(2, 2); await dlg.waitFor({ state: 'hidden' }); await sleep(700);
      mark('protect', t0);
      const third = p.getByTestId('pattern-card').nth(2);
      await smoothScroll(p, await third.evaluate((el) => el.getBoundingClientRect().top - 120), 1200); await sleep(1500);
      await third.getByRole('button', { name: 'Protect from sync' }).click(); await p.mouse.move(2, 2);
      await third.getByRole('button', { name: 'Unprotect' }).waitFor({ timeout: 8000 }); await sleep(3200);
      mark('end', t0);
    } },
  // Mocked: POST /community-patterns/submit and GET /community-patterns/outbox; POST /patterns/preview-export is the real read-only readiness check.
  share: { dev: 'laptop', url: '/patterns',
    mock: mockShare,
    prep: async (p, T) => { await p.locator('#patterns-search').waitFor(); await jumpTo(p, p.getByText('Source', { exact: true }).first(), 130); },
    run: async (p, T) => {
      const t0 = Date.now();
      await sleep(1200); await p.locator('#patterns-source').selectOption('local'); await sleep(900);
      await p.locator('#patterns-search').fill(T.adsieve.shareSearch); await sleep(1800);
      await jumpTo(p, p.getByTestId('pattern-card').first(), 140); await sleep(2200);
      mark('card', t0);
      await watchMasks(p);
      await p.getByTestId('pattern-card').filter({ hasText: `#${T.adsieve.sharePattern}` }).first().getByText(/^#\d+$/).click();
      const dlg = p.getByRole('dialog'); await dlg.waitFor(); await sleep(1200);
      await dlg.getByRole('tab', { name: 'Share' }).click(); await p.mouse.move(2, 2);
      await dlg.getByText(/^Ready( with warnings)?$/).waitFor({ timeout: 15000 }); await sleep(2400);
      mark('ready', t0);
      await sleep(3600);
      mark('tier', t0);
      await dlg.getByLabel('Share at').scrollIntoViewIfNeeded(); await sleep(3000);
      mark('send', t0);
      await dlg.getByRole('button', { name: 'Share to AdSieve' }).click(); await p.mouse.move(2, 2);
      await dlg.getByText('Published', { exact: true }).waitFor({ timeout: 15000 });
      await dlg.getByText('Sharing state').scrollIntoViewIfNeeded(); await sleep(3500);
      mark('end', t0);
    } },
  stats: { dev: 'phone', url: '/stats',
    mock: guardWrites,
    prep: async (p) => { await p.locator('#stats-adsieve').waitFor(); await jumpTo(p, p.locator('#stats-adsieve h2'), 140); },
    run: async (p) => {
      await sleep(2800); await smoothScroll(p, 560, 3000); await sleep(2600); await smoothScroll(p, 640, 3200); await sleep(2800);
    } },
};
