// DOM helpers, dialogs, toasts, formatters and shared states. Nothing here uses innerHTML.
import { describeError } from './api.js';

export const SVG_NS = 'http://www.w3.org/2000/svg';

export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key in node && typeof value !== 'string') node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  append(node, children);
  return node;
}

export function append(parent, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    parent.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return parent;
}

export const clear = (node) => { node.replaceChildren(); return node; };

const ICONS = {
  overview: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  settings: 'M4 7h10M18 7h2M4 17h2M10 17h10M14 4v6M6 14v6',
  copy: 'M9 9h10v11H9zM5 15V4h10',
  refresh: 'M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7',
  check: 'M5 12l4 4 10-10',
  close: 'M6 6l12 12M18 6L6 18',
  sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41',
  moon: 'M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z',
  chevron: 'M6 9l6 6 6-6',
};

// The AdSieve mark is the app's AdSieveIcon (one colour, so it follows the text colour). The Culvert art is
// the project's own icon pair, greyed in CSS and swapped by mode.
function brandIcon(name, extra) {
  if (name === 'culvert') {
    return h('span', { class: `brand-icon ${extra}`.trim(), 'aria-hidden': 'true' },
      h('img', { class: 'culvert-icon culvert-light', src: 'img/culvert.svg', alt: '', width: 200, height: 160 }),
      h('img', { class: 'culvert-icon culvert-dark', src: 'img/culvert-dark.svg', alt: '', width: 200, height: 160 }));
  }
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 200 160');
  svg.setAttribute('class', `service-icon ${extra}`.trim());
  svg.setAttribute('fill', 'currentColor');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const add = (tag, attrs) => {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
    svg.append(node);
  };
  [[40, 24, 26], [66, 12, 38], [94, 18, 32], [122, 10, 40], [148, 26, 24]].forEach(([x, y, height]) => add('rect', { x, y, width: 12, height, rx: 6 }));
  add('path', { d: 'M22 62 H178 L122 108 V126 H78 V108 Z', stroke: 'currentColor', 'stroke-width': 8, 'stroke-linejoin': 'round' });
  add('rect', { x: 82, y: 134, width: 12, height: 22, rx: 6 });
  add('rect', { x: 106, y: 134, width: 12, height: 16, rx: 6 });
  return svg;
}

// The MinusPod logo for the current mode (CSS shows one of the pair).
export const logo = (alt = '') => [
  h('img', { class: 'logo logo-light', src: 'img/logo.svg', alt, width: 520, height: 160 }),
  h('img', { class: 'logo logo-dark', src: 'img/logo-dark.svg', alt, width: 520, height: 160 }),
];

export function icon(name, extra = '') {
  if (name === 'culvert' || name === 'adsieve') return brandIcon(name, extra);
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', `icon ${extra}`.trim());
  const path = document.createElementNS(SVG_NS, 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}

// Formatters
const KB = 1024;
export function bytes(n) {
  if (n === null || n === undefined) return '-';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let value = Number(n);
  let i = 0;
  while (value >= KB && i < units.length - 1) { value /= KB; i += 1; }
  return `${i === 0 ? value : value.toFixed(value >= 100 ? 0 : 1)} ${units[i]}`;
}
export const num = (n) => (n === null || n === undefined ? '-' : Number(n).toLocaleString());
export const percent = (n) => (n === null || n === undefined ? '-' : `${Number(Number(n).toFixed(1))}%`);
const DURATION_UNITS = [['day', 86400], ['hour', 3600], ['minute', 60], ['second', 1]];
// The two largest units from the first non-zero one, zero units dropped: "1 hour 5 minutes", "45 seconds".
export function duration(seconds) {
  if (seconds === null || seconds === undefined) return '-';
  let left = Math.round(Number(seconds));
  const counts = DURATION_UNITS.map(([, size]) => { const n = Math.floor(left / size); left -= n * size; return n; });
  const first = counts.findIndex((n) => n > 0);
  if (first < 0) return '0 seconds';
  return counts.slice(first, first + 2)
    .map((n, i) => (n ? `${n} ${DURATION_UNITS[first + i][0]}${n === 1 ? '' : 's'}` : null))
    .filter(Boolean).join(' ');
}
export function dateTime(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
}
export const clock = (d = new Date()) => d.toLocaleTimeString([], { hour12: false });
export const shortHash = (hash) => (hash && hash.length > 20 ? `${hash.slice(0, 8)}...${hash.slice(-6)}` : hash || '-');
export const words = (id) => String(id).replaceAll('_', ' ');
const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1);
export const sentence = (id) => capitalize(words(id));

const CAPS = {
  worker_requests: ['Worker requests', 'requests'],
  durable_object_requests: ['Durable Object requests', 'requests'],
  durable_object_duration: ['Durable Object duration', 'GB-seconds'],
  d1_writes: ['D1 writes', 'writes'],
};
// Label and unit for a relay cap key; an unknown key reads as plain words.
export const capInfo = (key) => CAPS[key] || [sentence(key), 'units'];

// Toasts: keep #toasts in the topmost open <dialog> so top-layer modals never dim or block it.
let toastHost = null;
function activeToastTarget(closing = null) {
  const open = [...document.querySelectorAll('dialog[open]')].filter((d) => d !== closing);
  return open.length ? open[open.length - 1] : document.body;
}
function syncToastHost(closing = null) {
  if (!toastHost && typeof document !== 'undefined' && document.body) {
    toastHost = h('div', { class: 'toasts', id: 'toasts', 'aria-live': 'polite', 'aria-atomic': 'false' });
  }
  if (!toastHost) return null;
  const target = activeToastTarget(closing);
  if (target && toastHost.parentNode !== target) target.append(toastHost);
  return toastHost;
}
if (typeof document !== 'undefined' && document.body) syncToastHost();

export function toast(message, tone = 'success') {
  const before = toastHost?.parentNode;
  const host = syncToastHost();
  const item = h('div', { class: `toast toast-${tone}`, role: tone === 'error' ? 'alert' : 'status' },
    h('span', { class: 'toast-text', text: message }),
    closeButton('Dismiss', () => item.remove()));
  // A live region that just moved may not announce a child added in the same frame.
  if (before && host.parentNode !== before) requestAnimationFrame(() => host.append(item));
  else host.append(item);
  setTimeout(() => item.remove(), tone === 'error' ? 9000 : 4500);
}

// The one close X: 28 px on a fine pointer, a 44 px target on a coarse one.
export const closeButton = (label, onclick) => h('button', { class: 'icon-btn', type: 'button', 'aria-label': label, onclick }, icon('close'));

async function copyText(text, label = 'Copied') {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${label}.`);
  } catch {
    toast('Could not copy to the clipboard.', 'error');
  }
}

// Buttons and badges
export function button(label, { variant = 'secondary', onclick, type = 'button', large = false, ...rest } = {}) {
  return h('button', { class: `btn btn-${variant}${large ? ' btn-lg' : ''}`, type, onclick, ...rest }, label);
}

export function badge(text, tone = 'muted') {
  return h('span', { class: `badge badge-${tone}`, text, title: text });
}

// Disables controls while an async job runs.
export async function whileBusy(controls, job) {
  const list = [controls].flat().filter(Boolean);
  list.forEach((c) => { c.disabled = true; c.setAttribute('aria-busy', 'true'); });
  try {
    return await job();
  } finally {
    list.forEach((c) => { c.disabled = false; c.removeAttribute('aria-busy'); });
  }
}

export function hashChip(hash, label = 'hash') {
  return h('span', { class: 'hash' },
    h('code', { text: shortHash(hash), title: hash }),
    h('button', {
      class: 'icon-btn', type: 'button', 'aria-label': `Copy ${label} ${shortHash(hash)}`,
      onclick: () => copyText(hash, `Copied ${label}`),
    }, icon('copy')));
}

export const facts = (pairs) => h('dl', { class: 'facts' }, pairs.flatMap(([label, value]) => [h('dt', { text: label }), h('dd', {}, value ?? '-')]));

export const errorLine = () => h('p', { class: 'form-error', role: 'alert', hidden: true });

const watchedErrors = new WeakMap();
export function clearFieldError(control, error) {
  if (error) {
    error.hidden = true;
    error.textContent = '';
  }
  control.removeAttribute('aria-invalid');
  if (error?.id) {
    const ids = (control.getAttribute('aria-describedby') || '').split(/\s+/).filter((id) => id && id !== error.id);
    if (ids.length) control.setAttribute('aria-describedby', ids.join(' '));
    else control.removeAttribute('aria-describedby');
  }
}

export function setFieldError(control, error, message) {
  if (!error.id) error.id = control.id ? `${control.id}-error` : `err-${Math.random().toString(36).slice(2, 8)}`;
  error.textContent = message;
  error.hidden = false;
  control.setAttribute('aria-invalid', 'true');
  const ids = new Set((control.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean));
  ids.add(error.id);
  control.setAttribute('aria-describedby', [...ids].join(' '));
  let bound = watchedErrors.get(control);
  if (!bound) {
    bound = new Set();
    watchedErrors.set(control, bound);
    const onEdit = () => bound.forEach((errEl) => clearFieldError(control, errEl));
    control.addEventListener('input', onEdit);
    control.addEventListener('change', onEdit);
  }
  bound.add(error);
}

// Returns the trimmed lowercase 64-hex value, or shows the error line and returns null.
export function readHash(control, error, noun) {
  const value = control.value.trim().toLowerCase();
  if (!HEX64.test(value)) {
    setFieldError(control, error, `Enter a ${noun} of 64 hexadecimal characters.`);
    control.focus();
    return null;
  }
  clearFieldError(control, error);
  return value;
}

// Page structure
const BRANDS = { Culvert: 'culvert', AdSieve: 'adsieve' };
export const brandTitle = (text, tag = 'h2', props = {}) => h(tag, { ...props, class: `${props.class || ''}${BRANDS[text] ? ' with-icon' : ''}`.trim() || null },
  BRANDS[text] ? icon(BRANDS[text]) : null, text);

export function pageHead(title, ...actions) {
  return h('div', { class: 'page-head' },
    brandTitle(title, 'h1', { tabindex: -1, id: 'page-title' }),
    actions.length ? h('div', { class: 'page-actions' }, actions) : null);
}

export function card(title, ...children) {
  return h('section', { class: 'card' }, title ? h('h2', { class: 'card-title', text: title }) : null, children);
}

export function stat(label, value, hint) {
  return h('div', { class: 'stat' },
    h('div', { class: 'stat-label', text: label }),
    h('div', { class: 'stat-value' }, value),
    hint ? h('div', { class: 'stat-hint' }, hint) : null);
}

// A grid of stat tiles. Each tile spans three subgrid rows (label, value, hint), so values share a baseline.
// `cols` is the column count from 1024 px; below that the grid has two.
export const statGrid = (tiles, cols = 2) => h('div', { class: 'stat-grid', 'data-cols': cols }, tiles);

// A card whose body folds away; the open state persists in localStorage like the app's Settings sections.
export function collapsible({ title, subtitle, key, defaultOpen = false }, ...children) {
  const stored = localStorage.getItem(key);
  let open = stored === null ? defaultOpen : stored === 'true';
  const body = h('div', { class: 'collapsible-body', id: `${key}-body` }, children);
  const caret = icon('chevron', 'caret');
  const noteId = subtitle ? `${key}-note` : null;
  const note = subtitle ? h('p', { class: 'hint collapsible-note', id: noteId, text: subtitle }) : null;
  const toggle = h('button', {
    type: 'button', class: 'collapsible-toggle', 'aria-controls': body.id,
    'aria-describedby': noteId || null, onclick: () => set(!open),
  }, h('span', { class: 'card-title collapsible-title', text: title }), caret);
  const header = h('div', { class: 'collapsible-head' }, h('h2', { class: 'collapsible-heading' }, toggle), note);
  function set(next) {
    open = next;
    localStorage.setItem(key, String(open));
    toggle.setAttribute('aria-expanded', String(open));
    body.hidden = !open;
    caret.classList.toggle('open', open);
  }
  set(open);
  return h('section', { class: 'card' }, header, body);
}

export function callout(text, tone = 'info') {
  return h('p', { class: `callout callout-${tone}`, role: tone === 'error' ? 'alert' : null, text });
}

// Section links styled as the app's underline tab strip: they wrap, so every section stays visible.
function tabs(items, current, label) {
  return h('nav', { class: 'tabs', 'aria-label': label },
    items.map(([path, text]) => h('a', {
      class: 'tab', href: `#${path}`, text, 'aria-current': path === current ? 'page' : null,
    })));
}

// A page with a title, a tab strip and one view per tab; an unknown path shows the first tab.
export function tabbedPage(root, { title, label, items, views }, { path, state }) {
  const current = items.some(([p]) => p === path) ? path : items[0][0];
  const body = h('div', { class: 'stack' });
  root.append(pageHead(title), tabs(items, current, label), body);
  views[current](body, state);
}

function skeleton(rows = 3) {
  return h('div', { class: 'skeleton-group', role: 'status', 'aria-label': 'Loading' },
    Array.from({ length: rows }, () => h('div', { class: 'skeleton' })));
}

export function emptyState(text, action) {
  return h('div', { class: 'empty' }, h('p', { text }), action || null);
}

function notConfigured(service) {
  const name = service === 'culvert' ? 'Culvert' : 'AdSieve';
  return h('div', { class: 'empty' },
    h('p', { text: `${name} is not set up yet.` }),
    h('a', { class: 'btn btn-primary', href: '#/settings', text: `Set up ${name}` }));
}

// Distinguishes a dashboard failure from an upstream answer.
export function errorPanel(err, noun, retry) {
  if (err.code === 'not_configured' && err.service) return notConfigured(err.service);
  const { headline, detail } = describeError(err, noun);
  return h('div', { class: 'error-panel', role: 'alert' },
    h('p', { class: 'error-title', text: headline }),
    h('p', { class: 'error-detail', text: detail }),
    retry ? button('Retry', { variant: 'secondary', onclick: retry }) : null);
}

// Loads data into a container with a skeleton, an error panel and a Retry button.
// `load` gets an AbortSignal; run() reloads and cancels the one in flight, run.abort() just cancels.
// With immediate: false nothing loads until the first run().
export function loader(container, noun, load, render, { rows = 3, immediate = true } = {}) {
  let seq = 0;
  let controller = null;
  async function run() {
    const mine = ++seq;
    controller?.abort();
    controller = new AbortController();
    clear(container).append(skeleton(rows));
    try {
      const data = await load(controller.signal);
      if (mine !== seq) return;
      clear(container);
      render(data, run);
    } catch (err) {
      if (mine !== seq) return;
      clear(container).append(errorPanel(err, noun, run));
    }
  }
  run.abort = () => { seq += 1; controller?.abort(); };
  run.done = immediate ? run() : Promise.resolve();
  return run;
}

// Table on wide screens, stacked cards on narrow ones (CSS switches on data-label).
const dataRow = (columns, row) => h('tr', {}, columns.map((c) => h('td', {
  class: [c.num ? 'num' : '', c.primary ? 'primary' : '', c.actions ? 'actions' : '', c.stacked ? 'stacked' : ''].join(' ').trim() || null,
  'data-label': c.actions ? null : c.label,
}, c.cell(row))));

// Only a table that scrolls sideways is a keyboard stop; a removed table is dropped.
const tableWatch = new ResizeObserver((entries) => {
  for (const { target } of entries) {
    const wrap = target.closest('.table-wrap');
    if (!target.isConnected || !wrap) { tableWatch.unobserve(target); continue; }
    const scrolls = wrap.scrollWidth > wrap.clientWidth;
    for (const [name, value] of [['role', 'region'], ['tabindex', '0'], ['aria-label', wrap.dataset.label]]) {
      if (scrolls) wrap.setAttribute(name, value);
      else wrap.removeAttribute(name);
    }
  }
});

export function dataTable(columns, rows, { caption } = {}) {
  const head = h('tr', {}, columns.map((c) => h('th', { scope: 'col', class: c.num ? 'num' : null, text: c.actions ? '' : c.label })));
  const wrap = h('div', { class: 'table-wrap' },
    h('table', { class: 'data' }, caption ? h('caption', { class: 'sr-only', text: caption }) : null,
      h('thead', {}, head), h('tbody', {}, rows.map((row) => dataRow(columns, row)))));
  wrap.dataset.label = caption || 'Table';
  tableWatch.observe(wrap);
  tableWatch.observe(wrap.firstChild);
  return wrap;
}

// A cursor-paged table. "Load more" appends rows; update(item) swaps one row. Items are matched by `key`.
export function pagedTable(container, { noun, columns, caption, fetchPage, emptyText, key }) {
  let items = [];
  let next = null;
  let seq = 0;
  let tbody = null;
  const note = h('p', { class: 'muted small', role: 'status' });
  const more = h('div', { class: 'center' });

  const showMore = () => {
    note.textContent = `${num(items.length)} ${noun} loaded${next ? ', more available' : ''}.`;
    more.replaceChildren(...(next ? [button('Load more', { onclick: () => load(true) })] : []));
  };

  async function load(append) {
    const mine = ++seq;
    if (append) more.querySelector('button')?.setAttribute('disabled', '');
    else clear(container).append(skeleton(4));
    try {
      const page = await fetchPage(append ? next : '');
      if (mine !== seq) return;
      next = page.next || null;
      if (append) {
        items = items.concat(page.items);
        tbody.append(...page.items.map((row) => dataRow(columns, row)));
        showMore();
      } else {
        items = page.items;
        if (!items.length) { clear(container).append(emptyState(emptyText())); return; }
        const table = dataTable(columns, items, { caption });
        tbody = table.querySelector('tbody');
        showMore();
        clear(container).append(note, table, more);
      }
    } catch (err) {
      if (mine !== seq) return;
      if (append) more.replaceChildren(errorPanel(err, `more ${noun}`, () => load(true)));
      else clear(container).append(errorPanel(err, noun, () => load(false)));
    }
  }

  load(false);
  return {
    reload: () => load(false),
    update(updated) {
      const i = items.findIndex((item) => key(item) === key(updated));
      if (i < 0) return;
      items[i] = updated;
      tbody.children[i].replaceWith(dataRow(columns, updated));
    },
  };
}

// Dialogs
const dialogs = [];
const INTERACTIVE = 'summary,a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
let lastActivated = null;
let previousBodyOverflow = '';

if (typeof document !== 'undefined') {
  const recordActivation = (e) => {
    const el = e.target instanceof Element ? e.target.closest(INTERACTIVE) : null;
    if (el) lastActivated = el;
  };
  document.addEventListener('pointerdown', recordActivation, true);
  document.addEventListener('click', recordActivation, true);
  document.addEventListener('focusin', (e) => {
    if (e.target instanceof Element && e.target !== document.body && e.target !== document.documentElement) {
      lastActivated = e.target.closest(INTERACTIVE) || e.target;
    }
  }, true);
}

function openDialog(dialog, opener) {
  if (dialogs.length === 0) previousBodyOverflow = document.body.style.overflow;
  document.body.style.overflow = 'hidden';
  document.body.append(dialog);
  dialogs.push(dialog);
  dialog.addEventListener('close', () => {
    const idx = dialogs.indexOf(dialog);
    if (idx >= 0) dialogs.splice(idx, 1);
    if (dialogs.length === 0) document.body.style.overflow = previousBodyOverflow;
    syncToastHost(dialog);
    const active = document.activeElement;
    const focusMoved = active && active !== document.body && !dialog.contains(active);
    dialog.remove();
    if (focusMoved) return;
    if (opener?.isConnected) opener.focus();
    else if (dialogs.length) {
      const top = dialogs[dialogs.length - 1];
      (top.querySelector(INTERACTIVE) || top).focus();
    }
  });
  dialog.showModal();
  syncToastHost();
}

export function modal({ title, body, footer, wide = false, label }) {
  const opener = (lastActivated?.isConnected ? lastActivated : null) || document.activeElement;
  lastActivated = null;
  const titleId = `dlg-${Math.random().toString(36).slice(2, 8)}`;
  const dialog = h('dialog', { class: `modal${wide ? ' modal-wide' : ''}`, 'aria-labelledby': titleId, 'aria-label': label },
    h('div', { class: 'modal-panel' },
      h('header', { class: 'modal-head' },
        h('h2', { id: titleId, text: title }),
        closeButton('Close dialog', () => dialog.dispatchEvent(new Event('cancel', { cancelable: true })) && dialog.close())),
      h('div', { class: 'modal-body' }, body),
      footer ? h('footer', { class: 'modal-foot' }, footer) : null));
  openDialog(dialog, opener);
  return dialog;
}

// The one confirm-and-submit path for state changes: names the action and target, keeps its input on
// failure, toasts `success` (text or fn of the result) and resolves true once `run` succeeds.
export function confirmDialog({ title, lead, target, confirmLabel, busyLabel, tone = 'primary', body, requireWord, run, success }) {
  return new Promise((resolve) => {
    let busy = false;
    let done = false;
    let currentBusyLabel = busyLabel;
    const error = errorLine();
    const confirm = button(confirmLabel, { variant: tone === 'danger' ? 'destructive' : 'primary', type: 'submit' });
    const cancel = button('Cancel', { variant: 'secondary' });
    const setConfirm = ({ label, tone: nextTone, busyLabel: nextBusy } = {}) => {
      if (label !== undefined) confirm.textContent = label;
      if (nextTone !== undefined) {
        confirm.classList.toggle('btn-destructive', nextTone === 'danger');
        confirm.classList.toggle('btn-primary', nextTone !== 'danger');
      }
      if (nextBusy !== undefined) currentBusyLabel = nextBusy;
    };
    let word = null;
    if (requireWord) {
      word = h('input', { class: 'input', id: 'confirm-word', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false' });
      confirm.disabled = true;
      word.addEventListener('input', () => { confirm.disabled = word.value.trim() !== requireWord; });
    }
    const formId = `confirm-${Math.random().toString(36).slice(2, 8)}`;
    confirm.setAttribute('form', formId);
    const bodyNode = typeof body === 'function' ? body({ setConfirm }) : body;
    const form = h('form', { class: 'stack', id: formId, novalidate: true },
      h('p', { class: 'lead', text: lead }),
      target ? h('p', { class: 'target' }, h('span', { class: 'muted', text: 'Target: ' }), target) : null,
      bodyNode || null,
      word ? h('div', { class: 'field' },
        h('label', { for: 'confirm-word' }, 'Type ', h('strong', { text: requireWord }), ' to confirm'), word) : null,
      error);
    const dialog = modal({ title, body: form, footer: [cancel, confirm] });
    const closeBtn = dialog.querySelector('.modal-head .icon-btn');
    const finish = (ok) => { done = true; resolve(ok); if (dialog.open) dialog.close(); };
    cancel.addEventListener('click', () => finish(false));
    dialog.addEventListener('cancel', (e) => { if (busy) e.preventDefault(); });
    dialog.addEventListener('close', () => { if (!done) resolve(false); });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (busy) return;
      busy = true;
      error.hidden = true;
      const originalLabel = confirm.textContent;
      if (currentBusyLabel) confirm.textContent = currentBusyLabel;
      const controls = [confirm, cancel, closeBtn, word].filter(Boolean);
      try {
        const result = await whileBusy(controls, run);
        if (success) toast(typeof success === 'function' ? success(result) : success);
        finish(true);
      } catch (err) {
        const { headline, detail } = describeError(err);
        error.textContent = detail ? `${headline} ${detail}` : headline;
        error.hidden = false;
      } finally {
        confirm.textContent = originalLabel;
        if (word) confirm.disabled = word.value.trim() !== requireWord;
        busy = false;
      }
    });
    (form.querySelector('input, select, textarea') || confirm).focus();
  });
}

// Form field with a visible label and optional hint.
export function field(id, label, control, hint) {
  control.id = id;
  const hintId = `${id}-hint`;
  if (hint) control.setAttribute('aria-describedby', hintId);
  return h('div', { class: 'field' },
    h('label', { for: id, text: label }), control, hint ? h('p', { class: 'hint', id: hintId, text: hint }) : null);
}

// A checkbox whose native input overlays the whole row, so the target is the row (44 px on coarse pointers).
export function checkbox(id, text) {
  const box = h('input', { type: 'checkbox', id });
  return { box, row: h('label', { class: 'check', for: id }, box, h('span', { class: 'check-box', 'aria-hidden': 'true' }, icon('check')), h('span', { text })) };
}

export const input = (props = {}) => h('input', { class: 'input', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', ...props });
export const select = (options, value, props = {}) => h('select', { class: 'select', ...props },
  options.map(([v, text]) => h('option', { value: v, text, selected: v === value })));

export const HEX64 = /^[0-9a-f]{64}$/;
export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export class FormError extends Error {}
