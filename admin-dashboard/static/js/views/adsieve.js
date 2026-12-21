import { adsieve } from '../api.js';
import { button, callout, card, field, h, HEX64, input, confirmDialog, pageHead, select, tabs, toast } from '../ui.js';
import { mountPatterns } from './patterns.js';
import { mountScopes } from './scopes.js';
import { mountSubmitters } from './submitters.js';

const TABS = [
  ['/adsieve/patterns', 'Patterns'], ['/adsieve/submitters', 'Submitters'],
  ['/adsieve/scopes', 'Ad scopes'], ['/adsieve/shows', 'Shows'],
];

export function mountAdsieve(root, { path, state }) {
  const current = TABS.some(([p]) => p === path) ? path : TABS[0][0];
  const body = h('div', { class: 'stack' });
  root.append(pageHead('AdSieve'), tabs(TABS, current, 'AdSieve sections'), body);
  const views = {
    '/adsieve/patterns': mountPatterns, '/adsieve/submitters': mountSubmitters,
    '/adsieve/scopes': mountScopes, '/adsieve/shows': mountShows,
  };
  views[current](body, state);
}

function mountShows(body) {
  const hash = input({ placeholder: '64 hexadecimal characters' });
  const mode = select([['true', 'Archive the show'], ['false', 'Resume the show']], 'true');
  const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
  const result = h('p', { class: 'muted', role: 'status' });
  const form = h('form', { class: 'card stack', novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    const value = hash.value.trim().toLowerCase();
    error.hidden = HEX64.test(value);
    if (!error.hidden) { error.textContent = 'Enter a show hash of 64 hexadecimal characters.'; hash.focus(); return; }
    const archived = mode.value === 'true';
    confirmDialog({
      title: archived ? 'Archive this show?' : 'Resume this show?',
      lead: archived
        ? 'Its active patterns move to archived and stop syncing to clients.'
        : 'Its archived patterns are published again where a fresh submission would be accepted.',
      target: value.slice(0, 8) + '...' + value.slice(-6), confirmLabel: archived ? 'Archive show' : 'Resume show', tone: archived ? 'danger' : 'primary',
      run: async () => {
        const res = await adsieve.post(`/admin/shows/${value}/archive`, { archived });
        result.textContent = `${res.archived ? 'Archived' : 'Resumed'} ${res.changed} patterns.`;
        toast(result.textContent);
      },
    });
  } },
  h('h2', { class: 'card-title', text: 'Show archive' }),
  callout('AdSieve has no list of shows. Copy a show hash from a pattern on the Patterns tab.'),
  field('show-hash', 'Show hash', hash), field('show-mode', 'Action', mode), error,
  button('Continue', { variant: 'primary', type: 'submit' }), result);
  body.append(form);
}
