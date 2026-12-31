// Patterns video: the learned-pattern list, detail and edit forms, and Pattern Cleanup from run to approval.
// Writes (edit save, cleanup run, approve, undo) are mocked in-page so the live instance is unchanged.
import { sleep, smoothScroll, jumpTo, typeSlow, waitForWaveform, openSection, watchMasks } from '../helpers.mjs';
const api = (path) => new RegExp(`/api/v1${path}(\\?.*)?$`);
const reply = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
const findPattern = async (p, T, term = T.patterns.sponsor) => { const s = p.locator('#patterns-search'); await s.waitFor(); await s.fill(term); await sleep(1500); await jumpTo(p, p.getByTestId('pattern-card').first(), 140); };
const openDetail = async (p, id) => { await watchMasks(p); const card = id ? p.getByTestId('pattern-card').filter({ hasText: `#${id}` }).first() : p.getByTestId('pattern-card').first(); await card.getByText(/^#\d+$/).click(); await p.getByRole('dialog').waitFor(); await sleep(600); };

async function guardWrites(p) {
  await p.route(/\/api\/v1\//, (route) => {
    const m = route.request().method();
    if (m === 'GET' || m === 'HEAD') return route.fallback();
    return route.abort('blockedbyclient');
  });
}

async function mockEdit(p) {
  await guardWrites(p);
  const patched = new Map();
  await p.route(api('/patterns/\\d+'), async (route) => {
    const m = route.request().method();
    const id = Number(new URL(route.request().url()).pathname.split('/').pop());
    if (m === 'PUT' || m === 'PATCH') {
      const patch = route.request().postDataJSON() || {};
      patched.set(id, { ...(patched.get(id) || {}), ...patch });
      return reply(route, { id, ...patched.get(id) });
    }
    if (m === 'GET' && patched.has(id)) {
      const res = await route.fetch(); const body = await res.json();
      return reply(route, { ...body, ...patched.get(id) });
    }
    return route.fallback();
  });
  await p.route(api('/patterns'), async (route) => {
    if (route.request().method() !== 'GET' || !patched.size) return route.fallback();
    const res = await route.fetch(); const body = await res.json();
    if (Array.isArray(body.patterns)) body.patterns = body.patterns.map((x) => (patched.has(x.id) ? { ...x, ...patched.get(x.id) } : x));
    return reply(route, body);
  });
}

async function mockCleanupRun(p) {
  await guardWrites(p);
  let started = false;
  await p.route(api('/patterns/cleanup/run'), (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    started = true;
    return reply(route, { runId: 999, batches: 1 }, 202);
  });
  await p.route(api('/patterns/cleanup'), async (route) => {
    if (route.request().method() !== 'GET' || !started) return route.fallback();
    const res = await route.fetch(); const body = await res.json();
    return reply(route, { ...body, running: true, inProgress: true });
  });
}

const FALLBACK_SUGGESTIONS = [
  {
    id: 9001, runId: 120, patternId: 2041, kind: 'trim', status: 'pending', confidence: 0.94,
    reasons: ['Trailing host transition bleeds into show content.'],
    payload: { text: 'This episode is brought to you by Acme. Visit acme.example/show for 20% off your first order.' },
    before: {
      textTemplate: 'This episode is brought to you by Acme. Visit acme.example/show for 20% off your first order. And now back to the show.',
      category: 'sponsor', sourceContext: null, sponsor: 'Acme', introVariants: [], outroVariants: [], isActive: true, disabledReason: null,
    },
    applied: null, createdAt: '2026-12-30T14:20:00Z', reviewedAt: null,
    pattern: { id: 2041, sponsor: 'Acme', source: 'local', scope: 'podcast', networkId: null, podcastTitle: 'The Daily Tech Show', isActive: true, confirmationCount: 6, falsePositiveCount: 0, lastMatchedAt: '2026-12-29T12:00:00Z', createdAt: '2026-11-10T09:00:00Z' },
  },
  {
    id: 9002, runId: 120, patternId: 2048, kind: 'rename', status: 'pending', confidence: 0.91,
    reasons: ['Normalized sponsor brand casing to match existing patterns.'],
    payload: { sponsor: 'Globex Cloud' },
    before: {
      textTemplate: 'Deploy faster with globex cloud. Start your free trial at globex.example.',
      category: 'sponsor', sourceContext: null, sponsor: 'globex cloud', introVariants: [], outroVariants: [], isActive: true, disabledReason: null,
    },
    applied: null, createdAt: '2026-12-30T14:20:00Z', reviewedAt: null,
    pattern: { id: 2048, sponsor: 'globex cloud', source: 'local', scope: 'global', networkId: null, podcastTitle: null, isActive: true, confirmationCount: 4, falsePositiveCount: 0, lastMatchedAt: '2026-12-28T16:00:00Z', createdAt: '2026-11-18T11:00:00Z' },
  },
];

async function mockCleanupReview(p) {
  await guardWrites(p);
  const statusMap = new Map();
  const seen = new Map(FALLBACK_SUGGESTIONS.map((s) => [s.id, s]));
  await p.route(api('/patterns/cleanup/suggestions'), async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const u = new URL(route.request().url());
    const want = u.searchParams.get('status') || 'pending';
    const list = FALLBACK_SUGGESTIONS.map((s) => (statusMap.has(s.id) ? { ...s, status: statusMap.get(s.id) } : s));
    return reply(route, { suggestions: list.filter((s) => s.status === want) });
  });
  await p.route(api('/patterns/cleanup/suggestions/\\d+/(approve|undo)'), (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    const parts = new URL(route.request().url()).pathname.split('/');
    const action = parts.pop(), id = Number(parts.pop());
    const next = action === 'approve' ? 'approved' : 'pending';
    statusMap.set(id, next);
    const base = seen.get(id) || { id };
    return reply(route, { ...base, status: next, reviewedAt: new Date().toISOString() });
  });
}

export const BEATS = {
  list: { dev: 'laptop', url: '/patterns',
    prep: async (p) => { await jumpTo(p, p.getByText(/^Scope$/).first(), 130); },
    run: async (p) => { await sleep(2500); await smoothScroll(p, 520, 3200); await sleep(2500); } },
  merge: { dev: 'laptop', url: '/patterns',
    prep: async (p) => { await jumpTo(p, p.getByText(/^Merge suggestions$/).first(), 130); },
    run: async (p) => { await sleep(2500); await smoothScroll(p, 420, 3000); await sleep(2000); } },
  create: { dev: 'laptop', url: (T) => `/feeds/${T.patterns.feed}/episodes/${T.patterns.heldEpisode}`,
    prep: async (p) => { await jumpTo(p, p.getByText(/^Held for review \(/i).first(), 150); },
    run: async (p, T) => {
      await sleep(1500); await p.getByTestId('open-editor-held-0').click(); await p.getByRole('dialog').waitFor(); await waitForWaveform(p); await sleep(1500);
      const dlg = p.getByRole('dialog'), editLink = dlg.getByRole('button', { name: /^edit$/ });
      if (await editLink.count()) { await editLink.click(); await sleep(600); }
      const sponsor = dlg.getByPlaceholder(/BetterHelp/); await sponsor.fill(''); await typeSlow(sponsor, T.patterns.sponsor, 90); await sleep(1200);
      await p.getByRole('dialog').getByRole('button', { name: /^Confirm$/ }).click(); await sleep(5000);
    } },
  detail: { dev: 'laptop', url: '/patterns',
    prep: async (p, T) => { await findPattern(p, T); },
    run: async (p, T) => { await sleep(1500); await openDetail(p, T.patterns.patternId); await sleep(6000); } },
  edit: { dev: 'laptop', url: '/patterns',
    mock: mockEdit,
    prep: async (p, T) => { await findPattern(p, T, T.patterns.editSearch); await openDetail(p, T.patterns.editId); },
    run: async (p) => {
      await sleep(1200); await p.getByRole('dialog').getByRole('button', { name: /^Edit$/ }).click(); await sleep(1800);
      await p.getByRole('dialog').locator('#pattern-category').selectOption('sponsor'); await sleep(1500);
      await p.getByRole('dialog').getByRole('button', { name: /^Save$/ }).click(); await sleep(3500);
    } },
  cleanuprun: { dev: 'laptop', url: '/settings',
    mock: mockCleanupRun,
    prep: (p) => openSection(p, /^Pattern cleanup/i, 110, { settings: true }),
    run: async (p) => { await sleep(2500); await p.getByRole('button', { name: /^Run now$/ }).click(); await sleep(5500); } },
  cleanup: { dev: 'laptop', url: '/patterns?tab=cleanup',
    mock: mockCleanupReview,
    prep: async (p) => { await p.getByRole('list', { name: 'Cleanup suggestions' }).waitFor({ timeout: 20000 }); await sleep(800); },
    run: async (p) => {
      await sleep(3000); await smoothScroll(p, 260, 2000); await sleep(1500);
      const first = p.getByRole('listitem').first(), pid = (await first.innerText()).match(/#(\d+)/)[1];
      await first.getByRole('button', { name: /^Approve/ }).click(); await sleep(3000);
      await p.locator('#cleanup-status').selectOption('approved'); await sleep(2500);
      await p.getByRole('listitem').filter({ hasText: `#${pid}` }).first().getByRole('button', { name: /^Undo/ }).click(); await sleep(3500);
    } },
  cleanupstats: { dev: 'phone', url: '/stats',
    prep: (p) => jumpTo(p, p.getByRole('heading', { name: /^Pattern cleanup activity$/ }), 110),
    run: async (p) => { await sleep(1500); await smoothScroll(p, 900, 5200); await sleep(1200); } },
};
