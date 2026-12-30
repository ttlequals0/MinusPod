import { culvert, getCloudflareUsage } from '../api.js';
import {
  badge, button, callout, capInfo, card, clock, dataTable, emptyState, h, loader, num, percent, whileBusy,
} from '../ui.js';

export const WARN_PERCENT = 60;
const FULL_PERCENT = 100;
const MEMORY_WARN_SHARE = 0.9;

const level = (pct) => (pct >= FULL_PERCENT ? 'high' : pct >= WARN_PERCENT ? 'warn' : 'ok');
const decimal = (n) => Number(n).toLocaleString(undefined, { maximumFractionDigits: 1 });
const dayLabel = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleDateString([], { month: 'short', day: 'numeric', timeZone: 'UTC' });

// The warning or danger badge for a cap percent; null below the warn level.
export function capBadge(pct) {
  const tone = level(pct);
  if (tone === 'ok') return null;
  return tone === 'high' ? badge('Cap reached', 'danger') : badge(`Over ${WARN_PERCENT}%`, 'warning');
}

function highestLine(cap) {
  const { highest } = cap;
  if (!highest.date) return h('p', { class: 'muted small', text: 'No usage in the last 7 days.' });
  return h('p', { class: 'row-line small tabular' },
    h('span', { class: 'muted', text: `Highest of the last 7 days: ${percent(highest.percent)} on ${dayLabel(highest.date)} (UTC)` }),
    capBadge(highest.percent));
}

function capRow(cap, relay) {
  const [label, unit] = capInfo(cap.cap);
  const id = `cf-cap-${cap.cap}`;
  const estimate = cap.cap === 'durable_object_duration' && relay
    ? h('p', { class: 'muted small tabular', text: `Relay estimate for today, from stream time: ${num(relay.used)} GB-seconds (${percent(relay.percent)}).` })
    : null;
  return h('div', { class: 'cap' },
    h('div', { class: 'cap-head' }, h('label', { for: id, text: label }), h('strong', { class: 'tabular', text: percent(cap.today.percent) })),
    h('progress', { id, class: `meter meter-${level(cap.today.percent)}`, max: 100, value: Math.min(100, cap.today.percent) }),
    h('p', { class: 'muted small tabular', text: `Today so far: ${decimal(cap.today.used)} of ${num(cap.limit)} ${unit}` }),
    highestLine(cap),
    estimate);
}

function problems(day) {
  const p = day.problems;
  const items = [
    [p.workerExceptions, 'exception', 'exceptions'], [p.workerResourceLimitErrors, 'resource-limit error', 'resource-limit errors'],
    [p.cpuLimitErrors, 'CPU-limit error', 'CPU-limit errors'], [p.memoryLimitErrors, 'memory-limit error', 'memory-limit errors'],
  ].filter(([count]) => count > 0);
  if (!items.length) return h('span', { class: 'muted', text: 'None' });
  return h('span', { class: 'badge-row' }, items.map(([count, one, many]) => badge(`${num(count)} ${count === 1 ? one : many}`, 'danger')));
}

// "18,000 (18%)": the percent turns into a warning or danger badge at the warn level and at the cap.
function capCell(text, pct) {
  const tone = level(pct);
  if (tone === 'ok') return h('span', { class: 'cap-cell' }, `${text} (${percent(pct)})`);
  return h('span', { class: 'cap-cell' }, `${text} `, badge(percent(pct), tone === 'high' ? 'danger' : 'warning'));
}

function memoryCell(day, limit) {
  const text = `${decimal(day.peakMemoryMb)} of ${limit} MB`;
  if (!day.peakMemoryMb) return '-';
  if (day.peakMemoryMb >= limit) return badge(text, 'danger');
  return day.peakMemoryMb >= limit * MEMORY_WARN_SHARE ? badge(text, 'warning') : text;
}

function daysTable(data) {
  const rows = [...data.days].reverse();
  return dataTable([
    { label: 'Day (UTC)', primary: true, cell: (d) => h('span', { class: 'row-line' }, d.date, d.partial ? badge('Today so far', 'muted') : null) },
    { label: 'Durable Object duration', num: true, cell: (d) => capCell(`${decimal(d.durableObjects.gbSeconds)} GB-s`, d.percents.durable_object_duration) },
    { label: 'Durable Object requests', num: true, cell: (d) => capCell(num(d.durableObjects.requests), d.percents.durable_object_requests) },
    { label: 'Worker requests', num: true, cell: (d) => capCell(num(d.workerRequests), d.percents.worker_requests) },
    { label: 'D1 rows written', num: true, cell: (d) => capCell(num(d.d1.rowsWritten), d.percents.d1_rows_written) },
    { label: 'D1 rows read', num: true, cell: (d) => capCell(num(d.d1.rowsRead), d.percents.d1_rows_read) },
    { label: 'Errors', cell: problems },
    { label: 'Peak memory', num: true, cell: (d) => memoryCell(d, data.memoryLimitMb) },
  ], rows, { caption: 'Cloudflare usage by day', wrapHead: true });
}

function scriptsTable(data) {
  return data.scripts.length ? dataTable([
    { label: 'Worker', primary: true, cell: (s) => s.name },
    { label: 'Worker requests', num: true, cell: (s) => num(s.workerRequests) },
    { label: 'Durable Object duration', num: true, cell: (s) => `${decimal(s.durableObjectGbSeconds)} GB-s` },
  ], data.scripts, { caption: 'Cloudflare usage by Worker' }) : emptyState('No Worker usage in the last 7 days.');
}

export function cloudflareUsage(body) {
  const holder = h('div', { class: 'stack' });
  let force = false;
  const refresh = button('Refresh', { onclick: () => { force = true; run(); } });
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
      callout('Figures are for the entire Cloudflare account, not only this relay. Caps are the Workers Free plan daily limits. Days are UTC.'),
      card('Daily caps', h('div', { class: 'caps' }, [...usage.caps].sort((a, b) => b.highest.percent - a.highest.percent).map((cap) => capRow(cap, relay)))),
      card('Last 7 days', daysTable(usage)),
      card('By Worker, last 7 days', scriptsTable(usage)));
  }, { rows: 5 });
}
