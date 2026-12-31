// Shared page helpers for the recorder, the screenshot tool and the beat modules.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const D = path.dirname(fileURLToPath(import.meta.url));
// Device pixel sizes; each matches an Xvfb screen described in docs/videos/README.md.
export const DEVICES = JSON.parse(fs.readFileSync(path.join(D, 'devices.json'), 'utf8'));
// targets.json names the instance, the feeds and episodes each video uses, and the strings that must never be on screen.
export function loadTargets() {
  const file = process.env.TARGETS || path.join(D, 'targets.json');
  if (!fs.existsSync(file)) throw new Error(`missing ${file}: copy targets.example.json and fill it in`);
  const T = JSON.parse(fs.readFileSync(file, 'utf8'));
  T.sensitive = [...T.leakPatterns, ...(T.excludeShows || [])].join('|');
  return T;
}
// The web UI session cookie, from MINUSPOD_SESSION or a cookies.txt file named by MINUSPOD_COOKIES.
export function sessionCookie() {
  const fromFile = process.env.MINUSPOD_COOKIES && fs.readFileSync(process.env.MINUSPOD_COOKIES, 'utf8').split('\n').map((l) => l.split('\t')).find((f) => f[5] === 'session')?.[6];
  const value = process.env.MINUSPOD_SESSION || fromFile;
  if (!value) throw new Error('set MINUSPOD_SESSION to the session cookie value, or MINUSPOD_COOKIES to a cookies.txt path');
  return value;
}
// A logged-in browser context pinned to Ayu dark, sized for one device; `scale` 1 gives CSS pixels for headless screenshots.
// `anonymous` skips the session cookie, for a beats file that walks first-run setup on a fresh instance.
export async function openContext(browser, T, device, { scale = DEVICES[device].DSF, anonymous = false } = {}) {
  const DEV = DEVICES[device];
  const ctx = await browser.newContext({ viewport: { width: DEV.W / DEV.DSF, height: DEV.H / DEV.DSF }, deviceScaleFactor: scale, isMobile: device === 'phone', hasTouch: device === 'phone', colorScheme: 'dark' });
  if (!anonymous) await ctx.addCookies([{ name: 'session', value: sessionCookie(), domain: T.cookieDomain, path: '/', httpOnly: true, secure: true }]);
  const health = await fetch(T.baseUrl.replace(/\/ui\/?$/, '') + '/api/v1/health', { signal: AbortSignal.timeout(5000) });
  if (!health.ok) throw new Error(`health check failed: HTTP ${health.status}`);
  const { version } = await health.json();
  const origin = new URL(T.baseUrl).origin;
  // Keep Ayu dark and prevent theme/dialog preference writes from mutating the live instance.
  const prefs = { theme: 'dark', themeId: 'ayu', whatsNewSeenVersion: version };
  await ctx.route((u) => u.origin === origin && u.pathname === '/api/v1/settings/preferences', (route) => {
    const m = route.request().method();
    if (m === 'PUT' || m === 'PATCH') {
      try { Object.assign(prefs, route.request().postDataJSON() || {}); } catch {}
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ preferences: { ...prefs } }) });
  });
  await ctx.addInitScript((v) => {
    localStorage.setItem('theme', 'dark');
    localStorage.setItem('themeId', 'ayu');
    localStorage.setItem('whatsNewSeenVersion', JSON.stringify(v));
    localStorage.setItem('minuspod.prefs', JSON.stringify({ theme: 'dark', themeId: 'ayu', whatsNewSeenVersion: v }));
  }, version);
  if (T.excludeShows?.length) await dropExcludedShows(ctx, T);
  return ctx;
}
// Excluded shows are removed from the app's own GET JSON, so no card, chart bar or row renders for them; hideSensitive stays as the backstop.
async function dropExcludedShows(ctx, T) {
  const RE = new RegExp(T.excludeShows.join('|'), 'i'), origin = new URL(T.baseUrl).origin;
  const isObj = (v) => v && typeof v === 'object' && !Array.isArray(v);
  const hit = (v) => typeof v === 'string' ? RE.test(v) : Array.isArray(v) ? v.some(hit) : isObj(v) ? Object.values(v).some(hit) : false;
  const strip = (v) => Array.isArray(v) ? v.filter((e) => !(isObj(e) && hit(e))).map(strip) : isObj(v) ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, strip(x)])) : v;
  await ctx.route((u) => u.origin === origin && u.pathname.startsWith('/api/v1/'), async (route) => {
    const req = route.request();
    if (req.method() !== 'GET' || !['fetch', 'xhr'].includes(req.resourceType())) return route.fallback();
    try {
      const res = await route.fetch();
      if (!res.ok() || !/json/i.test(res.headers()['content-type'] || '')) return await route.fulfill({ response: res });
      return await route.fulfill({ response: res, body: JSON.stringify(strip(await res.json())) });
    } catch { return route.fallback(); }
  });
}
// Phone takes get the app's touch-target sizes; every take loses the text caret.
export const PAGE_CSS = {
  phone: `input, select, textarea { font-size: 16px; }
  button, summary, [role="switch"], .touch-target { min-width: 44px; min-height: 44px; }
  @media (max-width: 639.98px) { .touch-target-row { min-width: 0; } .touch-compact { min-width: 36px; min-height: 36px; } }
  input:not([type="checkbox"]):not([type="radio"]):not([type="range"]), select { min-height: 44px; }
  summary:not(.flex) { padding-block: 12px; }
  * { caret-color: transparent !important; }`,
  other: '* { caret-color: transparent !important; }',
};

// A beats file that types a throwaway password sets this so password and URL inputs stay visible; text matches are still hidden.
let showInputs = false;
export const setShowInputs = (v) => { showInputs = v; };

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// Targets name processed episodes as "slug/id".
export const episodeUrl = (se) => { const [slug, id] = se.split('/'); return `/feeds/${slug}/episodes/${id}`; };
export async function smoothScroll(page, px, ms) {
  await page.evaluate(([px, ms]) => new Promise((done) => {
    const start = window.scrollY, t0 = performance.now();
    const ease = (t) => t < 0.5 ? 2 * t * t : -1 + (4 - 2 * t) * t;
    const step = (now) => { const t = Math.min(1, (now - t0) / ms); window.scrollTo(0, start + px * ease(t)); if (t < 1) requestAnimationFrame(step); else done(); };
    requestAnimationFrame(step);
  }), [px, ms]);
}
// Scroll so that `locator` sits `offset` px below the top of the viewport; jumpTo does it off camera, in one step.
export async function scrollTo(page, locator, offset = 120, ms = 1200) {
  const y = await locator.evaluate((el) => el.getBoundingClientRect().top);
  await smoothScroll(page, y - offset, ms);
}
export const jumpTo = (page, locator, offset = 120) => scrollTo(page, locator, offset, 10);
export async function typeSlow(locator, text, delay = 70) { await locator.click(); for (const ch of text) { await locator.pressSequentially(ch, { delay: 0 }); await sleep(delay); } }
// Open a collapsible settings or feed section by its header text and return the header.
export async function expandSection(p, re) {
  const h = p.getByRole('button', { name: re }).first(); await h.scrollIntoViewIfNeeded();
  if ((await h.getAttribute('aria-expanded')) === 'false') await h.click();
  await sleep(800); return h;
}
// Settings page: fold the Notifications group so webhook endpoints stay off screen.
export async function collapseNotifications(p) {
  for (const name of [/^Webhooks/, /^Email/, /^Notifications/]) { const h = p.getByRole('button', { name }).first(); if (await h.count() && (await h.getAttribute('aria-expanded')) === 'true') { await h.click(); await sleep(300); } }
}
// Expand a section and park its header `offset` px from the top; `settings` first folds the Notifications group.
export async function openSection(p, re, offset = 130, { settings = false } = {}) {
  if (settings) {
    // Sections sit in group tabs ("General (6)"); open the tab that holds this one.
    for (const tab of await p.getByRole('button', { name: /\(\d+\)$/ }).all()) { if (await p.getByRole('button', { name: re }).count()) break; await tab.click(); await sleep(400); }
    await collapseNotifications(p);
  }
  const h = await expandSection(p, re); await jumpTo(p, h, offset); return h;
}

// Every rendered text node (a dropdown's selected value included), image alt text and input value that matches the sensitive pattern, or any URL in an input.
// Returns the elements to hide, each lifted to the smallest ancestor that has other content (the row or block the hit sits in).
const SENSITIVE_HITS = ({ pattern, hide, collapse, inputs }) => {
  const RE = new RegExp(pattern, 'i'), hits = [];
  const visible = (e) => { for (; e; e = e.parentElement) { if (e.tagName === 'OPTION') { if (!e.selected) return false; continue; } if (/^(SCRIPT|STYLE|NOSCRIPT)$/.test(e.tagName)) return false; const cs = getComputedStyle(e); if (cs.visibility === 'hidden' || cs.display === 'none') return false; } return true; };
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); let n;
  while ((n = w.nextNode())) if (RE.test(n.textContent) && visible(n.parentElement)) hits.push([n.parentElement, n.textContent]);
  document.querySelectorAll('img[alt]').forEach((i) => { if (RE.test(i.alt) && visible(i)) hits.push([i, i.alt]); });
  if (inputs) document.querySelectorAll('input, textarea').forEach((i) => { if (i.type !== 'hidden' && visible(i) && i.value !== '' && i.value !== 'https://adsieve.minuspod.app' && (i.type === 'password' || i.type === 'url' || /https?:\/\//.test(i.value) || RE.test(i.value))) hits.push([i, i.value]); });
  // A text hit hides its row; an input hit climbs to the labelled row around it (the "Feed URL:" line, a settings field).
  const hasText = (el) => { const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let t; while ((t = tw.nextNode())) if (t.textContent.trim() && !t.parentElement.closest('svg')) return true; return false; };
  if (hide) hits.forEach(([el, t]) => {
    if (el.tagName === 'OPTION') el = el.closest('select');  // the painted value belongs to the select
    // A bare URL (a feed link, a webhook endpoint) takes its whole line, label and copy button included.
    let box = el.closest('tr, li, [role="row"], [role="listitem"], label') || (/^\s*https?:\/\//.test(t) && el.parentElement) || el;
    const up = el.matches('input, textarea') ? (b) => !hasText(b) : (b) => b.parentElement.children.length === 1;
    while (box.parentElement && box.parentElement !== document.body && up(box)) box = box.parentElement;
    // collapse removes the row before a take; mid-take hiding keeps the layout still.
    if (collapse) box.style.display = 'none'; else box.style.visibility = 'hidden';
  });
  return hits.map(([, t]) => t.trim().slice(0, 60));
};
// Episode ids (and prefixes) rendered as "episode xxxxxxxx" are rewritten to a placeholder, not blanked.
const MASK_EPISODE_IDS = () => {
  const re = /(episode\s+)(?!a1b2c3d4\b)[0-9a-f]{8}\b/gi, w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); let n;
  while ((n = w.nextNode())) if (re.test(n.textContent)) { re.lastIndex = 0; n.textContent = n.textContent.replace(re, '$1a1b2c3d4'); } else re.lastIndex = 0;
};
// Rewrite the "Origin episode:" and "Podcast:" values in a pattern dialog to placeholders.
const MASK_PATTERN_ROWS = () => {
  const FIX = { 'Origin episode:': 'a1b2c3d4e5f6', 'Podcast:': 'example-podcast' }, w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); let n; const labels = [];
  while ((n = w.nextNode())) if (FIX[n.textContent.trim()]) labels.push(n);
  for (const l of labels) {
    const val = l.parentElement.nextElementSibling; if (!val || val.textContent.trim() === FIX[l.textContent.trim()]) continue;
    const t = document.createTreeWalker(val, NodeFilter.SHOW_TEXT); let first = null, x; while ((x = t.nextNode())) { if (!first) first = x; else x.textContent = ''; }
    if (first) first.textContent = FIX[l.textContent.trim()];
  }
};
// Re-apply the masks on every DOM change so a dialog opened mid-take never shows a real id or slug.
export async function watchMasks(page) {
  await page.evaluate((src) => { const fns = src.map((f) => new Function(`return (${f})`)()); const run = () => fns.forEach((f) => f()); run(); new MutationObserver(run).observe(document.body, { childList: true, subtree: true, characterData: true }); }, [String(MASK_EPISODE_IDS), String(MASK_PATTERN_ROWS)]);
}
export async function hideSensitive(page, T, { collapse = false } = {}) { await page.evaluate(MASK_EPISODE_IDS); await page.evaluate(MASK_PATTERN_ROWS); await page.evaluate(SENSITIVE_HITS, { pattern: T.sensitive, hide: true, collapse, inputs: !showInputs }); }
// The same walk after hiding: anything still rendered that matches is a leak, and the take is refused.
export async function leakCheck(page, T, name) {
  const hits = await page.evaluate(SENSITIVE_HITS, { pattern: T.sensitive, hide: false, inputs: !showInputs });
  if (hits.length) throw new Error(`LEAK in ${name}: ${hits[0]}`);
  const row = await page.evaluate(() => { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); let n; while ((n = w.nextNode())) { if (n.textContent.trim() !== 'Origin episode:') continue; const v = n.parentElement.nextElementSibling?.textContent.trim(); if (v !== 'a1b2c3d4e5f6') return v ? 'a value other than the placeholder' : 'an empty value'; } return null; });
  if (row) throw new Error(`LEAK in ${name}: Origin episode shows ${row}`);
}
// Resolve once a waveform canvas inside the open dialog has drawn real peaks, not a blank or loading box.
export async function waitForWaveform(p, timeout = 60000) {
  await p.waitForFunction(() => {
    const dlg = document.querySelector('[role="dialog"]') || document.body;
    if (/Loading waveform/.test(dlg.innerText)) return false;
    // wavesurfer renders inside a shadow root, so walk those too.
    const canvases = []; const walk = (root) => { root.querySelectorAll('*').forEach((el) => { if (el.tagName === 'CANVAS') canvases.push(el); if (el.shadowRoot) walk(el.shadowRoot); }); }; walk(dlg);
    return canvases.some((c) => {
      if (c.width < 50 || c.height < 100) return false;  // the main waveform, not the window minimap
      const ctx = c.getContext('2d'); if (!ctx) return false;
      const row = ctx.getImageData(0, Math.floor(c.height / 2), c.width, 1).data;
      let lit = 0; for (let i = 3; i < row.length; i += 4) if (row[i] > 0) lit++;
      return lit > c.width * 0.05;
    });
  }, null, { timeout });
  await sleep(300);
}

// Keeps hiding and checking while a take runs, so a dialog or toast opened mid-beat is caught too. Returns a stop() that rethrows a leak.
export function guard(page, T, name, every = 400) {
  let error = null, busy = false;
  const timer = setInterval(async () => {
    if (busy || error) return; busy = true;
    try { await hideSensitive(page, T); await leakCheck(page, T, name); } catch (e) { if (!/Target closed|Execution context was destroyed|navigation/i.test(String(e))) error = e; } finally { busy = false; }
  }, every);
  return async () => { clearInterval(timer); while (busy) await sleep(50); if (error) throw error; };
}

// Page-drawn pointer dot and click ripple; the recorder does not capture the real cursor. Install with ctx.addInitScript(POINTER, size).
export const POINTER = (size) => {
  const install = () => {
    if (document.getElementById('demo-cursor')) return;
    const style = document.createElement('style');
    style.textContent = `#demo-cursor { position: fixed; z-index: 2147483647; left: -99px; top: -99px; width: ${size}px; height: ${size}px; margin: -${size / 2}px 0 0 -${size / 2}px; border-radius: 50%; background: rgba(255,255,255,0.35); border: 2px solid rgba(255,255,255,0.95); box-shadow: 0 0 0 1px rgba(0,0,0,0.5); pointer-events: none; transition: transform 90ms ease-out, background 90ms; }
      #demo-cursor.down { transform: scale(0.7); background: rgba(232,178,74,0.9); }
      .demo-ripple { position: fixed; z-index: 2147483646; width: ${size}px; height: ${size}px; margin: -${size / 2}px 0 0 -${size / 2}px; border-radius: 50%; border: 3px solid rgba(232,178,74,0.95); pointer-events: none; animation: demo-ripple 550ms ease-out forwards; }
      @keyframes demo-ripple { to { transform: scale(3.4); opacity: 0; } }`;
    document.head.appendChild(style);
    const dot = document.createElement('div'); dot.id = 'demo-cursor'; document.body.appendChild(dot);
    const place = (e) => { if (e.clientX < 5 && e.clientY < 5) return; dot.style.left = e.clientX + 'px'; dot.style.top = e.clientY + 'px'; };
    document.addEventListener('mousemove', place, true);
    document.addEventListener('mousedown', (e) => {
      place(e); dot.classList.add('down');
      const ring = document.createElement('div'); ring.className = 'demo-ripple'; ring.style.left = e.clientX + 'px'; ring.style.top = e.clientY + 'px';
      document.body.appendChild(ring); setTimeout(() => ring.remove(), 600);
    }, true);
    document.addEventListener('mouseup', () => dot.classList.remove('down'), true);
  };
  if (document.body) install(); else document.addEventListener('DOMContentLoaded', install);
};
// Glide the pointer to the element, hold, then click where the pointer is.
export async function pointerClick(page, locator) {
  await locator.waitFor({ state: 'visible' }); await locator.scrollIntoViewIfNeeded();
  const b = await locator.boundingBox();
  await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 28 }); await sleep(350);
  await page.mouse.down(); await sleep(110); await page.mouse.up(); await sleep(450);
}
export async function pointerType(page, locator, text, delay = 55) { await pointerClick(page, locator); await locator.pressSequentially(text, { delay }); await sleep(350); }
