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
  culvert: 'M5 12a7 7 0 0 1 14 0M8.5 12a3.5 3.5 0 0 1 7 0M12 12v8',
  adsieve: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  settings: 'M4 7h10M18 7h2M4 17h2M10 17h10M14 4v6M6 14v6',
  copy: 'M9 9h10v11H9zM5 15V4h10',
  refresh: 'M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7',
  check: 'M5 12l4 4 10-10',
  close: 'M6 6l12 12M18 6L6 18',
};

export function icon(name) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'icon');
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
export function duration(seconds) {
  if (seconds === null || seconds === undefined) return '-';
  const s = Math.round(Number(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}
export function dateTime(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
}
export const clock = (d = new Date()) => d.toLocaleTimeString([], { hour12: false });
export const shortHash = (hash) => (hash && hash.length > 20 ? `${hash.slice(0, 8)}...${hash.slice(-6)}` : hash || '-');
export const words = (id) => String(id).replaceAll('_', ' ');
export const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// Toasts
let toastHost = null;
export function toast(message, tone = 'success') {
  if (!toastHost) {
    toastHost = h('div', { class: 'toasts', id: 'toasts' });
    document.body.append(toastHost);
  }
  const item = h('div', { class: `toast toast-${tone}`, role: tone === 'error' ? 'alert' : 'status' },
    h('span', { text: message }),
    h('button', { class: 'btn btn-ghost toast-close', type: 'button', 'aria-label': 'Dismiss', onclick: () => item.remove() }, icon('close')));
  toastHost.append(item);
  setTimeout(() => item.remove(), tone === 'error' ? 9000 : 4500);
}

export async function copyText(text, label = 'Copied') {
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
      class: 'btn btn-ghost btn-icon', type: 'button', 'aria-label': `Copy ${label} ${shortHash(hash)}`,
      onclick: () => copyText(hash, `Copied ${label}`),
    }, icon('copy')));
}

// Page structure
export function pageHead(title, ...actions) {
  return h('div', { class: 'page-head' },
    h('h1', { text: title, tabindex: -1, id: 'page-title' }),
    actions.length ? h('div', { class: 'page-actions' }, actions) : null);
}

export function card(title, ...children) {
  return h('section', { class: 'card' }, title ? h('h2', { class: 'card-title', text: title }) : null, children);
}

export function stat(label, value, hint) {
  return h('div', { class: 'stat' },
    h('div', { class: 'stat-label', text: label }),
    h('div', { class: 'stat-value' }, value),
    hint ? h('div', { class: 'stat-hint', text: hint }) : null);
}

export function callout(text, tone = 'info') {
  return h('p', { class: `callout callout-${tone}`, role: tone === 'error' ? 'alert' : null, text });
}

export function tabs(items, current, label) {
  return h('nav', { class: 'tabs', 'aria-label': label },
    items.map(([path, text]) => h('a', {
      class: 'tab', href: `#${path}`, text, 'aria-current': path === current ? 'page' : null,
    })));
}

export function skeleton(rows = 3) {
  return h('div', { class: 'skeleton-group', role: 'status', 'aria-label': 'Loading' },
    Array.from({ length: rows }, () => h('div', { class: 'skeleton' })));
}

export function emptyState(text, action) {
  return h('div', { class: 'empty' }, h('p', { text }), action || null);
}

export function notConfigured(service) {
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
export function loader(container, noun, load, render, { rows = 3 } = {}) {
  let seq = 0;
  async function run() {
    const mine = ++seq;
    clear(container).append(skeleton(rows));
    try {
      const data = await load();
      if (mine !== seq) return;
      clear(container);
      render(data, run);
    } catch (err) {
      if (mine !== seq) return;
      clear(container).append(errorPanel(err, noun, run));
    }
  }
  const done = run();
  run.done = done;
  return run;
}

// Table on wide screens, stacked cards on narrow ones (CSS switches on data-label).
export function dataTable(columns, rows, { caption } = {}) {
  const head = h('tr', {}, columns.map((c) => h('th', { scope: 'col', class: c.num ? 'num' : null, text: c.actions ? '' : c.label })));
  const body = rows.map((row) => h('tr', {}, columns.map((c) => h('td', {
    class: [c.num ? 'num' : '', c.primary ? 'primary' : '', c.actions ? 'actions' : '', c.stacked ? 'stacked' : ''].join(' ').trim() || null,
    'data-label': c.actions ? null : c.label,
  }, c.cell(row)))));
  return h('div', { class: 'table-wrap' },
    h('table', { class: 'data' }, caption ? h('caption', { class: 'sr-only', text: caption }) : null,
      h('thead', {}, head), h('tbody', {}, body)));
}

// Dialogs
const dialogs = [];

function openDialog(dialog, opener) {
  document.body.append(dialog);
  dialogs.push(dialog);
  dialog.addEventListener('close', () => {
    dialogs.splice(dialogs.indexOf(dialog), 1);
    dialog.remove();
    if (opener?.isConnected) opener.focus();
  });
  dialog.showModal();
}

export function modal({ title, body, footer, wide = false, label }) {
  const opener = document.activeElement;
  const titleId = `dlg-${Math.random().toString(36).slice(2, 8)}`;
  const dialog = h('dialog', { class: `modal${wide ? ' modal-wide' : ''}`, 'aria-labelledby': titleId, 'aria-label': label },
    h('div', { class: 'modal-panel' },
      h('header', { class: 'modal-head' }, h('h2', { id: titleId, text: title })),
      h('div', { class: 'modal-body' }, body),
      footer ? h('footer', { class: 'modal-foot' }, footer) : null));
  openDialog(dialog, opener);
  return dialog;
}

// A confirmation that names the action and target, keeps its input on failure and
// resolves true once `run` succeeds.
export function confirmDialog({ title, lead, target, confirmLabel, tone = 'primary', body, requireWord, run }) {
  return new Promise((resolve) => {
    let busy = false;
    let done = false;
    const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
    const confirm = button(confirmLabel, { variant: tone === 'danger' ? 'destructive' : 'primary', type: 'submit' });
    const cancel = button('Cancel', { variant: 'secondary' });
    let word = null;
    if (requireWord) {
      word = h('input', { class: 'input', id: 'confirm-word', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false' });
      confirm.disabled = true;
      word.addEventListener('input', () => { confirm.disabled = word.value.trim() !== requireWord; });
    }
    const form = h('form', { class: 'stack', novalidate: true },
      h('p', { class: 'lead', text: lead }),
      target ? h('p', { class: 'target' }, h('span', { class: 'muted', text: 'Target: ' }), target) : null,
      body || null,
      word ? h('div', { class: 'field' },
        h('label', { for: 'confirm-word' }, 'Type ', h('strong', { text: requireWord }), ' to confirm'), word) : null,
      error,
      h('div', { class: 'modal-actions' }, cancel, confirm));
    const dialog = modal({ title, body: form });
    const finish = (ok) => { done = true; resolve(ok); if (dialog.open) dialog.close(); };
    cancel.addEventListener('click', () => finish(false));
    dialog.addEventListener('cancel', (e) => { if (busy) e.preventDefault(); });
    dialog.addEventListener('close', () => { if (!done) resolve(false); });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (busy) return;
      busy = true;
      error.hidden = true;
      const controls = [confirm, cancel];
      try {
        await whileBusy(controls, run);
        finish(true);
      } catch (err) {
        error.textContent = describeError(err).detail;
        error.hidden = false;
      } finally {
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

export const input = (props = {}) => h('input', { class: 'input', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', ...props });
export const select = (options, value, props = {}) => {
  const el = h('select', { class: 'select', ...props },
    options.map(([v, text]) => h('option', { value: v, text, selected: v === value })));
  return el;
};

export const HEX64 = /^[0-9a-f]{64}$/;
export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export class FormError extends Error {}
