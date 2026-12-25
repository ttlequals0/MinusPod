import { adsieve } from '../api.js';
import { button, callout, confirmDialog, errorLine, field, h, input, loader, num, readHash, select, shortHash, stat, statGrid, tabbedPage } from '../ui.js';
import { mountPatterns } from './patterns.js';
import { mountScopes } from './scopes.js';
import { mountSubmitters } from './submitters.js';

const TABS = [
  ['/adsieve/patterns', 'Patterns'], ['/adsieve/submitters', 'Submitters'],
  ['/adsieve/scopes', 'Ad scopes'], ['/adsieve/shows', 'Shows'],
];

const STATS_TTL_MS = 60000;
let statsCache = null;

// Each tab switch remounts the page, so reuse a recent success instead of refetching.
async function loadStats(signal) {
  if (statsCache && Date.now() - statsCache.at < STATS_TTL_MS) return statsCache.data;
  try {
    const data = await adsieve.get('/v1/stats', signal);
    statsCache = { at: Date.now(), data };
    return data;
  } catch (err) {
    if (err?.code === 'not_configured') return 'not_configured';
    return null;
  }
}

export function mountAdsieve(root, ctx) {
  const totals = h('div', { class: 'stack' });
  // A failed fetch resolves to null so the tiles show a dash, not an error panel above the tabs.
  const reload = loader(totals, 'AdSieve totals', loadStats, (s) => {
    totals.hidden = s === 'not_configured';
    if (totals.hidden) return;
    const hint = s ? undefined : 'Could not be loaded';
    totals.append(statGrid([stat('Users', num(s?.active_users), hint), stat('Contributors', num(s?.contributors), hint)]));
  }, { rows: 2 });
  tabbedPage(root, {
    title: 'AdSieve', label: 'AdSieve sections', items: TABS, lead: totals,
    views: {
      '/adsieve/patterns': mountPatterns, '/adsieve/submitters': mountSubmitters,
      '/adsieve/scopes': mountScopes, '/adsieve/shows': mountShows,
    },
  }, ctx);
  return () => reload.abort();
}

function mountShows(body) {
  const hash = input({ placeholder: '64 hexadecimal characters' });
  const mode = select([['true', 'Archive the show'], ['false', 'Resume the show']], 'true');
  const error = errorLine();
  const result = h('p', { class: 'muted', role: 'status' });
  const submit = button('Archive show', { variant: 'primary', type: 'submit' });
  const syncSubmit = () => { submit.textContent = mode.value === 'true' ? 'Archive show' : 'Resume show'; };
  mode.addEventListener('change', syncSubmit);
  syncSubmit();
  const form = h('form', { class: 'card stack', novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    const value = readHash(hash, error, 'show hash');
    if (!value) return;
    const archived = mode.value === 'true';
    confirmDialog({
      title: archived ? 'Archive this show?' : 'Resume this show?',
      lead: archived
        ? 'Its active patterns move to archived and stop syncing to clients.'
        : 'Its archived patterns are published again where a fresh submission would be accepted.',
      target: shortHash(value),
      confirmLabel: archived ? 'Archive show' : 'Resume show',
      busyLabel: archived ? 'Archiving...' : 'Resuming...',
      tone: archived ? 'danger' : 'primary',
      success: (message) => message,
      run: async () => {
        const res = await adsieve.post(`/admin/shows/${value}/archive`, { archived });
        result.textContent = `${res.archived ? 'Archived' : 'Resumed'} ${res.changed} patterns.`;
        return result.textContent;
      },
    });
  } },
  h('h2', { class: 'card-title', text: 'Show archive' }),
  callout('AdSieve has no list of shows. Copy a show hash from a pattern on the Patterns tab.'),
  field('show-hash', 'Show hash', hash), field('show-mode', 'Action', mode), error,
  submit, result);
  body.append(form);
}
