// Local feeds video. Writes and local-feed API calls are mocked in-page so the live instance is unchanged.
// Targets: local.slug, local.title, local.description, local.audio (dummy mp3), local.artwork (cover png), local.episodeTitle, local.episodeId.
import fs from 'node:fs';
import { sleep, smoothScroll, scrollTo, jumpTo, typeSlow } from '../helpers.mjs';

const api = (path) => new RegExp(`/api/v1${path}(\\?.*)?$`);
const reply = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
const fixUrl = (p) => p.evaluate(() => {
  const fix = () => { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); let n; while ((n = w.nextNode())) if (/^\s*https?:\/\/\S+\s*$/.test(n.textContent) && !n.textContent.includes('your-server:8000')) n.textContent = 'https://your-server:8000/feeds/my-archive'; };
  fix(); if (!window.__fixUrl) window.__fixUrl = setInterval(fix, 100);
});
const feed = (T) => `/feeds/${T.local.slug}`;

function makeFeed(T, count, completed) {
  return {
    slug: T.local.slug, title: T.local.title, description: T.local.description, author: 'Local Archive',
    feedType: 'local', feedUrl: `https://your-server:8000/feeds/${T.local.slug}`,
    hasArtwork: true, artworkUrl: `/api/v1/feeds/${T.local.slug}/artwork`,
    episodeCount: count, processedCount: completed, awaitingApprovalCount: 0,
    processingMode: 'standard', createdAt: '2026-12-31T12:00:00Z', lastRefreshed: '2026-12-31T12:00:00Z',
    statusCounts: { completed, discovered: count - completed, pending: 0, processing: 0, failed: 0, permanently_failed: 0, deferred: 0, streamed: 0 },
  };
}

function makeEpisode(T, status) {
  const done = status === 'completed';
  const markers = done ? [
    { start: 0, end: 58, confidence: 0.96, category: 'sponsor', sponsor: 'Acme', source: 'llm', pass: 1, was_cut: true, approved: true, reviewer_status: 'confirmed', reviewer_note: 'Pre-roll sponsor read for Acme.', reason: 'Pre-roll sponsor read for Acme.' },
    { start: 536, end: 604, confidence: 0.95, category: 'sponsor', sponsor: 'Globex Cloud', source: 'llm', pass: 1, was_cut: true, approved: true, reviewer_status: 'confirmed', reviewer_note: 'Mid-roll sponsor read with promo URL.', reason: 'Mid-roll sponsor read with promo URL.' },
    { start: 1122, end: 1188, confidence: 0.93, category: 'sponsor', sponsor: 'Acme', source: 'pattern', pass: 1, was_cut: true, approved: true, reviewer_status: 'confirmed', reviewer_note: 'Closing sponsor mention.', reason: 'Closing sponsor mention.' },
  ] : [];
  return {
    id: T.local.episodeId, episodeId: T.local.episodeId, slug: T.local.slug, podcastSlug: T.local.slug,
    podcastTitle: T.local.title, title: T.local.episodeTitle,
    description: 'Archived local recording processed through the MinusPod pipeline.',
    publishedAt: '2026-12-31T12:00:00Z', duration: done ? 1120 : 1312, originalDuration: 1312,
    status, hasOriginalAudio: true, adsRemoved: markers.length, adMarkers: markers,
    pendingReviewMarkers: [], keptMarkers: [], rejectedAdMarkers: [],
    chaptersAvailable: done, transcriptAvailable: done, transcriptVttAvailable: done,
    latestRunSpend: done ? { totalCost: 0.0184, inputTokens: 28400, outputTokens: 1420 } : null,
    cumulativeSpend: done ? { totalCost: 0.0184, inputTokens: 28400, outputTokens: 1420 } : null,
    llmCost: done ? 0.0184 : 0,
  };
}

function makeSilentWav(seconds = 2) {
  const sr = 8000, samples = sr * seconds, dataSize = samples * 2;
  const buf = Buffer.alloc(44 + dataSize);
  buf.write('RIFF', 0); buf.writeUInt32LE(36 + dataSize, 4); buf.write('WAVEfmt ', 8);
  buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(sr, 24); buf.writeUInt32LE(sr * 2, 28); buf.writeUInt16LE(2, 32); buf.writeUInt16LE(16, 34);
  buf.write('data', 36); buf.writeUInt32LE(dataSize, 40);
  return buf;
}

async function mockLocal(p, T, stage) {
  let uploaded = stage !== 'create' && stage !== 'feedpage' && stage !== 'upload';
  let epStatus = stage === 'result' || stage === 'dashboard' ? 'completed' : stage === 'queue' ? 'processing' : 'discovered';
  const artBuf = fs.existsSync(T.local.artwork) ? fs.readFileSync(T.local.artwork) : Buffer.alloc(0);
  const audioBuf = fs.existsSync(T.local.audio) ? fs.readFileSync(T.local.audio) : makeSilentWav(2);
  const audioType = fs.existsSync(T.local.audio) ? 'audio/mpeg' : 'audio/wav';
  const serveAudio = (route) => route.fulfill({
    status: 200, contentType: audioType,
    headers: { 'Accept-Ranges': 'bytes', 'Content-Length': String(audioBuf.length) },
    body: audioBuf,
  });

  await p.route(/\/api\/v1\//, (route) => {
    const m = route.request().method();
    if (m === 'GET' || m === 'HEAD') return route.fallback();
    return route.abort('blockedbyclient');
  });
  await p.route(new RegExp(`/episodes/${T.local.slug}/.*\\.mp3(\\?.*)?$`), serveAudio);
  await p.route(api(`/feeds/${T.local.slug}/episodes/${T.local.episodeId}/(audio|original).*`), serveAudio);
  await p.route(api(`/feeds/${T.local.slug}/artwork`), (route) => {
    if (route.request().method() === 'POST') return reply(route, { message: 'Artwork updated' });
    return route.fulfill({ status: 200, contentType: 'image/png', body: artBuf });
  });
  await p.route(api('/feeds'), async (route) => {
    if (route.request().method() === 'POST') {
      return reply(route, { slug: T.local.slug, feedType: 'local', feedUrl: `https://your-server:8000/feeds/${T.local.slug}`, message: 'Created' }, 201);
    }
    if (route.request().method() === 'GET' && stage === 'dashboard') {
      const res = await route.fetch(); const body = await res.json();
      const feedObj = makeFeed(T, 1, 1);
      const list = Array.isArray(body.feeds) ? [...body.feeds] : [];
      list.splice(Math.min(2, list.length), 0, feedObj);
      return reply(route, { ...body, feeds: list, total: (body.total || list.length) + 1 });
    }
    return route.fallback();
  });
  await p.route(api(`/feeds/${T.local.slug}`), (route) => {
    if (route.request().method() !== 'GET') return reply(route, { ok: true });
    return reply(route, makeFeed(T, uploaded ? 1 : 0, epStatus === 'completed' ? 1 : 0));
  });
  await p.route(api(`/feeds/${T.local.slug}/episodes`), (route) => {
    if (route.request().method() === 'POST') {
      uploaded = true;
      return reply(route, { id: T.local.episodeId, episodeId: T.local.episodeId, title: T.local.episodeTitle, queued: false }, 201);
    }
    const eps = uploaded ? [makeEpisode(T, epStatus)] : [];
    return reply(route, { episodes: eps, total: eps.length, limit: 25, offset: 0 });
  });
  await p.route(api(`/feeds/${T.local.slug}/episodes/${T.local.episodeId}`), (route) => {
    if (route.request().method() !== 'GET') return reply(route, { ok: true });
    return reply(route, makeEpisode(T, epStatus));
  });
  await p.route(api(`/episodes/${T.local.slug}/${T.local.episodeId}/reprocess`), (route) => {
    epStatus = 'processing';
    return reply(route, { message: 'Queued for processing', queued: true }, 202);
  });
  if (stage === 'queue') {
    const job = {
      slug: T.local.slug, podcastSlug: T.local.slug, podcastTitle: T.local.title,
      episodeId: T.local.episodeId, title: T.local.episodeTitle, episodeTitle: T.local.episodeTitle,
      stage: 'Pass 1: Detecting ads', progress: 42, percent: 42, status: 'processing', lane: 'main',
    };
    await p.route(api('/status'), (route) => reply(route, {
      currentJob: job, jobs: [job], queueLength: 0, queuedEpisodes: [], feedRefreshes: [],
      lastUpdated: Date.now() / 1000, revision: 1,
      hold: { queuePaused: false, holdUntil: null, holdSince: null, offlineHeld: 0, offlineServices: [] },
    }));
    await p.route(api('/episodes/processing'), (route) => reply(route, [job]));
  }
}

export const BEATS = {
  create: { dev: 'phone', url: '/add',
    mock: (p, T) => mockLocal(p, T, 'create'),
    run: async (p, T) => {
      await sleep(900); await p.getByRole('button', { name: /Create local feed/ }).click(); await sleep(900);
      await typeSlow(p.locator('#localTitle'), T.local.title, 85); await sleep(500);
      await typeSlow(p.locator('#localDescription'), T.local.description, 45); await sleep(900);
      await p.locator('#localArtwork').setInputFiles(T.local.artwork); await sleep(900);
      await scrollTo(p, p.getByRole('button', { name: /^Create feed$/ }), 500, 1600); await sleep(900);
      await p.getByRole('button', { name: /^Create feed$/ }).click();
      await p.waitForURL(new RegExp(`/feeds/${T.local.slug}`), { timeout: 20000 }); await sleep(3500);
    } },
  feedpage: { dev: 'laptop', url: feed,
    mock: (p, T) => mockLocal(p, T, 'feedpage'),
    prep: async (p) => { await fixUrl(p); await p.evaluate(() => window.scrollTo(0, 0)); },
    run: async (p) => { await sleep(2500); await smoothScroll(p, 380, 3000); await sleep(2000); } },
  upload: { dev: 'laptop', url: feed,
    mock: (p, T) => mockLocal(p, T, 'upload'),
    prep: async (p) => { await fixUrl(p); await p.getByRole('tab', { name: /^Local audio$/ }).click(); await sleep(800); await jumpTo(p, p.getByRole('button', { name: /^Add episode$/ }).first(), 420); },
    run: async (p, T) => {
      await sleep(1500); await p.getByRole('button', { name: /^Add episode$/ }).first().click(); await p.locator('#add-ep-audio').waitFor(); await sleep(1200);
      await p.locator('#add-ep-audio').setInputFiles(T.local.audio); await sleep(1000);
      await typeSlow(p.locator('#add-ep-title'), T.local.episodeTitle, 70); await sleep(1000);
      await p.getByRole('button', { name: /^Add episode$/ }).last().click();
      await p.getByText(/Uploading/).waitFor({ state: 'hidden', timeout: 30000 }).catch(() => {}); await sleep(4000);
    } },
  process: { dev: 'laptop', url: (T) => `${feed(T)}/episodes/${T.local.episodeId}`,
    mock: (p, T) => mockLocal(p, T, 'process'),
    run: async (p) => { await sleep(2000); await p.getByRole('button', { name: /^(Re)?[Pp]rocess\s*$/ }).first().click(); await sleep(1800); await p.getByRole('menuitem').first().click(); await sleep(5500); } },
  queue: { dev: 'phone', url: '/queue',
    mock: (p, T) => mockLocal(p, T, 'queue'),
    run: async (p) => { await sleep(1000); await smoothScroll(p, 300, 1500); await sleep(5500); } },
  result: { dev: 'laptop', url: feed,
    mock: (p, T) => mockLocal(p, T, 'result'),
    prep: async (p, T) => { await p.getByRole('link', { name: T.local.episodeTitle }).first().click(); await p.waitForURL(/episodes\//); await sleep(1500); await fixUrl(p); await p.evaluate(() => window.scrollTo(0, 0)); },
    run: async (p) => { await sleep(2500); await scrollTo(p, p.getByText(/^Detected ads \(/i).first(), 130, 3200); await sleep(3000); } },
  dashboard: { dev: 'phone', url: '/',
    mock: (p, T) => mockLocal(p, T, 'dashboard'),
    run: async (p, T) => { await sleep(1200); const card = p.getByText(new RegExp(`^${T.local.title}$`)).first(); await scrollTo(p, card, 260, 2200); await sleep(3500); } },
};
