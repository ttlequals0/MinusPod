import { culvert, getCloudflareUsage } from '../api.js';
import {
  badge, button, callout, capInfo, card, clock, dataTable, emptyState, h, loader, num, percent, whileBusy,
} from '../ui.js';

export const WARN_PERCENT = 60;
export const FULL_PERCENT = 100;

const level = (pct) => (pct >= FULL_PERCENT ? 'high' : pct >= WARN_PERCENT ? 'warn' : 'ok');
const decimal = (n) => Number(n).toLocaleString(undefined, { maximumFractionDigits: 1 });
const dayLabel = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleDateString([], { month: 'short', day: 'numeric', timeZone: 'UTC' });

function highestLine(cap) {
  const { highest } = cap;
  if (!highest.date) return h('p', { class: 'muted small', text: 'No use in the last 7 days.' });
  const tone = level(highest.percent);
  return h('p', { class: 'row-line small tabular' },
    h('span', { class: 'muted', text: `Highest of the last 7 days: ${percent(highest.percent)} on ${dayLabel(highest.date)} (UTC)` }),
    tone === 'ok' ? null : badge(tone === 'high' ? 'At or over the cap' : 'Over 60%', tone === 'high' ? 'danger' : 'warning'));
}

function capRow(cap, relay) {
  const [label, unit] = capInfo(cap.cap);
  const id = `cf-cap-${cap.cap}`;
  const estimate = cap.cap === 'durable_object_duration' && relay
    ? h('p', { class: 'muted small tabular', text: `The relay's own estimate for today, from stream time: ${num(relay.used)} GB-seconds (${percent(relay.percent)}).` })
    : null;
  return h('div', { class: 'cap' },
    h('div', { class: 'cap-head' }, h('label', { for: id, text: label }), h('strong', { class: 'tabular', text: percent(cap.today.percent) })),
    h('progress', { id, class: `meter meter-${level(cap.today.percent)}`, max: 100, value: Math.min(100, cap.today.percent) }),
    h('p', { class: 'muted small tabular', text: `Today so far: ${decimal(cap.today.used)} of ${num(cap.limit)} ${unit}` }),
    highestLine(cap),
    estimate);
}

function problems(day) {
  const { workerExceptions, cpuLimitErrors, memoryLimitErrors } = day.problems;
  const items = [
    [workerExceptions, 'exceptions'], [cpuLimitErrors, 'CPU-limit errors'], [memoryLimitErrors, 'memory-limit errors'],
  ].filter(([count]) => count > 0);
  if (!items.length) return h('span', { class: 'muted', text: 'None' });
  return h('span', { class: 'badge-row' }, items.map(([count, text]) => badge(`${num(count)} ${text}`, 'danger')));
}

function daysTable(data) {
  const rows = [...data.days].reverse();
  return dataTable([
    { label: 'Day (UTC)', primary: true, cell: (d) => h('span', { class: 'row-line' }, d.date, d.partial ? badge('Today, partial', 'muted') : null) },
    { label: 'Durable Object duration', num: true, cell: (d) => `${decimal(d.durableObjects.gbSeconds)} GB-s (${percent(d.percents.durable_object_duration)})` },
    { label: 'Durable Object requests', num: true, cell: (d) => num(d.durableObjects.requests) },
    { label: 'Worker requests', num: true, cell: (d) => num(d.workerRequests) },
    { label: 'D1 rows written', num: true, cell: (d) => num(d.d1.rowsWritten) },
    { label: 'D1 rows read', num: true, cell: (d) => num(d.d1.rowsRead) },
    { label: 'Problems', cell: problems },
    { label: 'Peak memory', num: true, cell: (d) => (d.peakMemoryMb ? `${decimal(d.peakMemoryMb)} / ${data.memoryLimitMb} MB` : '-') },
  ], rows, { caption: 'Cloudflare usage by day', wrapHead: true });
}

function scriptsTable(data) {
  return data.scripts.length ? dataTable([
    { label: 'Worker', primary: true, cell: (s) => s.name },
    { label: 'Worker requests', num: true, cell: (s) => num(s.workerRequests) },
    { label: 'Durable Object duration', num: true, cell: (s) => `${decimal(s.durableObjectGbSeconds)} GB-s` },
  ], data.scripts, { caption: 'Cloudflare usage by Worker' }) : emptyState('No Worker use in the last 7 days.');
}

export function cloudflareUsage(body) {
  const holder = h('div', { class: 'stack' });
  const refresh = button('Refresh', { onclick: () => { force = true; run(); } });
  let force = false;
  body.append(h('div', { class: 'section-head' }, h('h2', { class: 'section-title', text: 'Cloudflare usage' }), refresh), holder);
  const run = loader(holder, 'Cloudflare usage', (signal) => whileBusy(refresh, async () => {
    const fresh = force;
    force = false;
    const [usage, metrics] = await Promise.all([
      getCloudflareUsage(fresh, signal),
      // The relay estimate is optional: a failed fetch must not hide the Cloudflare figures.
      culvert.get('/admin/v1/metrics', signal).catch(() => null),
    ]);
    return { usage, metrics };
  }), ({ usage, metrics }) => {
    const relay = metrics?.caps?.find((c) => c.cap === 'durable_object_duration');
    holder.append(
      h('p', { class: 'muted small', text: `Fetched at ${clock(new Date(usage.fetchedAt))}. Cloudflare figures are cached for up to 5 minutes.` }),
      callout('Figures are for the whole Cloudflare account, not only this relay. Caps are the Workers Free plan daily limits. Days are UTC.'),
      card('Daily caps', h('div', { class: 'caps' }, usage.caps.map((cap) => capRow(cap, relay)))),
      card('Last 7 days', daysTable(usage)),
      card('By Worker, last 7 days', scriptsTable(usage)));
  }, { rows: 5 });
}
