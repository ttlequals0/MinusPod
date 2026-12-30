import { adsieve, culvert, describeErrorText, getCloudflareUsage } from '../api.js';
import { FULL_PERCENT, WARN_PERCENT } from './cloudflare.js';
import { badge, brandTitle, bytes, button, callout, capInfo, clock, duration, h, icon, loader, num, pageHead, percent, stat, statGrid, SVG_NS } from '../ui.js';

const REFRESH_MS = 60000;
const failed = (r) => r.status === 'rejected';
const isUnreachable = (err) => err?.kind === 'network' || (err?.kind === 'dashboard' && (err?.code === 'upstream_unreachable' || err?.code === 'upstream_timeout'));

function formatCardError(err, noun) {
  if (err?.kind === 'upstream' && err?.status === 401) {
    return `Could not load ${noun}. The admin token was refused.`;
  }
  return describeErrorText(err, noun);
}

// Runs the calls together; a missing configuration fails the whole card so it shows the setup prompt.
async function settleCard(calls, setState) {
  try {
    const res = await Promise.allSettled(calls);
    const missing = res.find((r) => failed(r) && r.reason.code === 'not_configured');
    if (missing) throw missing.reason;
    const anyFailed = res.some(failed);
    const anyOk = res.some((r) => !failed(r));
    setState(!anyFailed ? 'ok' : anyOk ? 'partial' : 'error');
    return res;
  } catch (err) {
    setState(err?.code === 'not_configured' ? 'unconfigured' : 'error');
    throw err;
  }
}

function isSameFailure(primaryErr, secondaryErr) {
  return (isUnreachable(primaryErr) && isUnreachable(secondaryErr))
    || Boolean(primaryErr?.status && primaryErr.status === secondaryErr?.status && primaryErr.status >= 500);
}

const upDown = (down) => (down ? badge('Down', 'danger') : badge('Up', 'success'));

function cardFooter(results, retry, href, text) {
  return h('div', { class: 'button-row' }, results.some(failed) ? button('Retry', { onclick: retry }) : null,
    h('a', { class: 'btn btn-secondary', href, text }));
}

function sparkline(days) {
  const counts = days.map((d) => d.patterns);
  const max = Math.max(1, ...counts);
  const w = 112;
  const hgt = 32;
  const step = counts.length > 1 ? w / (counts.length - 1) : 0;
  const points = counts.map((c, i) => `${(i * step).toFixed(1)},${(hgt - 3 - (c / max) * (hgt - 6)).toFixed(1)}`).join(' ');
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', `0 0 ${w} ${hgt}`);
  svg.setAttribute('class', 'sparkline');
  svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', `Patterns added per day over the last ${counts.length} days: ${counts.join(', ')}`);
  const line = document.createElementNS(SVG_NS, 'polyline');
  line.setAttribute('points', points);
  svg.append(line);
  return svg;
}

function serviceCard(name, subtitle) {
  const status = h('span', { class: 'card-status' });
  const body = h('div', { class: 'card-body' });
  const root = h('section', { class: 'card service-card', 'aria-label': name },
    h('div', { class: 'card-head' }, brandTitle(name, 'h2', { class: 'card-title' }), status),
    h('p', { class: 'muted small', text: subtitle }), body);
  return { root, body, status };
}

function culvertCard(onState) {
  const { root, body, status } = serviceCard('Culvert', 'Feed relay');
  let cardState = 'error';
  const reload = loader(body, 'Culvert figures', (signal) => settleCard([
    culvert.get('/v1/health', signal), culvert.get('/v1/contract', signal), culvert.get('/admin/v1/health', signal),
    culvert.get('/admin/v1/metrics', signal), culvert.get('/admin/v1/limits', signal),
  ], (s) => { cardState = s; onState(); }), (results, retry) => {
    const [pub, contract, health, metrics, limits] = results;
    status.replaceChildren(upDown(failed(pub)));
    const lines = [];
    if (!failed(pub)) {
      lines.push(h('p', { class: 'muted small', text: `Version ${pub.value.version}${failed(contract) ? '' : `, contract ${contract.value.contract}`}.` }));
    } else {
      lines.push(callout(formatCardError(pub.reason, 'Culvert status'), 'error'));
    }
    if (failed(metrics) || failed(health) || failed(limits)) {
      const reason = [metrics, health, limits].find(failed).reason;
      if (!failed(pub) || !isSameFailure(pub.reason, reason)) {
        lines.push(callout(formatCardError(reason, 'admin figures'), 'error'));
      }
    }
    const instances = stat('Instances registered', failed(health) ? '-' : num(health.value.instancesTotal));
    if (failed(metrics)) {
      if (!failed(health)) lines.push(statGrid([instances]));
    } else {
      const m = metrics.value;
      const top = [...m.caps].sort((a, b) => b.percent - a.percent)[0];
      const errorTotal = failed(health) ? null : Object.values(health.value.errorPercentToday).reduce((a, b) => a + b, 0);
      lines.push(statGrid([
        stat('Relayed requests today', num(m.requests)),
        stat('Data today', bytes(m.bytes)),
        stat('Highest cap', top ? percent(top.percent) : '-', top ? capInfo(top.cap)[0] : undefined),
        stat('Error rate', errorTotal === null ? '-' : percent(errorTotal), failed(health) ? undefined : `of ${num(health.value.listenerRequestsToday)} listener requests, refused ones included`),
        instances,
      ]));
      lines.push(h('p', { class: 'muted small', text: `Estimates. Relay metrics lag by up to ${duration(m.lagSeconds)}.` }));
    }
    if (!failed(limits)) {
      const on = limits.value.killSwitch;
      lines.push(h('p', { class: 'row-line' }, h('span', { text: 'Kill switch' }), badge(on ? 'On' : 'Off', on ? 'danger' : 'muted')));
    }
    body.append(...lines, cardFooter(results, retry, '#/culvert', 'Open Culvert'));
  }, { rows: 4 });
  return { root, reload, state: () => cardState };
}

function adsieveCard(onState) {
  const { root, body, status } = serviceCard('AdSieve', 'Community ad-pattern server');
  let cardState = 'error';
  const reload = loader(body, 'AdSieve figures', (signal) => settleCard([
    adsieve.get('/health', signal), adsieve.get('/health/ready', signal), adsieve.get('/v1/stats', signal),
  ], (s) => { cardState = s; onState(); }), (results, retry) => {
    const [health, ready, stats] = results;
    status.replaceChildren(upDown(failed(health)));
    const lines = [];
    if (failed(health)) lines.push(callout(formatCardError(health.reason, 'AdSieve status'), 'error'));
    else {
      const v = health.value;
      lines.push(h('p', { class: 'muted small', text: `Version ${v.version}, contract ${v.contract_version}, ${v.environment}.` }));
      lines.push(h('p', { class: 'row-line' }, h('span', { text: 'Database' }),
        failed(ready) || ready.value.status !== 'ready'
          ? badge('Not ready', 'danger') : badge('Ready', 'success')));
    }
    if (failed(stats)) {
      if (!failed(health) || !isSameFailure(health.reason, stats.reason)) {
        lines.push(callout(formatCardError(stats.reason, 'totals'), 'error'));
      }
    } else {
      const s = stats.value;
      const week = s.added_per_day.reduce((a, d) => a + d.patterns, 0);
      lines.push(statGrid([
        stat('Patterns', num(s.patterns)),
        stat('Users', num(s.active_users)),
        stat('Contributors', num(s.contributors)),
        stat('Shows', num(s.shows)),
        stat('Added in 7 days', num(week), sparkline(s.added_per_day)),
      ]));
    }
    body.append(...lines, cardFooter(results, retry, '#/adsieve', 'Open AdSieve'));
  }, { rows: 4 });
  return { root, reload, state: () => cardState };
}

// Hidden until Cloudflare is set up, so an operator without it sees no extra card.
function cloudflareCard(onState) {
  const { root, body } = serviceCard('Cloudflare', 'Workers Free plan daily caps, whole account');
  root.hidden = true;
  let cardState = 'unconfigured';
  const reload = loader(body, 'Cloudflare usage', async (signal) => {
    try {
      return await settleCard([getCloudflareUsage(false, signal)], (s) => { cardState = s; onState(); });
    } catch (err) {
      if (err?.code !== 'not_configured') throw err;
      root.hidden = true;
      return null;
    }
  }, (results, retry) => {
    if (!results) return;
    root.hidden = false;
    const [usage] = results;
    const lines = [];
    if (failed(usage)) {
      lines.push(callout(formatCardError(usage.reason, 'Cloudflare usage'), 'error'));
    } else {
      const caps = usage.value.caps;
      const top = (pick) => caps.reduce((a, b) => (pick(b) > pick(a) ? b : a));
      const today = top((c) => c.today.percent);
      const week = top((c) => c.highest.percent);
      const hint = (cap, pct) => h('span', {}, `${capInfo(cap.cap)[0]} `, pct >= FULL_PERCENT ? badge('At the cap', 'danger') : pct >= WARN_PERCENT ? badge('Over 60%', 'warning') : null);
      lines.push(statGrid([
        stat('Highest cap today', percent(today.today.percent), hint(today, today.today.percent)),
        stat('Highest cap, last 7 days', percent(week.highest.percent), hint(week, week.highest.percent)),
      ]));
    }
    body.append(...lines, cardFooter(results, retry, '#/culvert/cloudflare', 'Open Cloudflare usage'));
  }, { rows: 2 });
  return { root, reload, state: () => cardState };
}

export function mountOverview(root) {
  const stamp = h('span', { class: 'muted small', role: 'status', text: 'Loading...' });
  const cards = [culvertCard(paintStamp), adsieveCard(paintStamp), cloudflareCard(paintStamp)];
  let updatedAt = 0;
  let busy = true;
  const refreshButton = button([icon('refresh'), 'Refresh'], { variant: 'secondary', onclick: refresh, disabled: true });

  // Also runs when a single card settles after its own Retry; skipped while a full refresh is in flight.
  function paintStamp() {
    if (busy) return;
    const active = cards.map((c) => c.state()).filter((s) => s !== 'unconfigured');
    const anyOk = active.some((s) => s === 'ok' || s === 'partial');
    const anyFailed = active.some((s) => s === 'error' || s === 'partial');
    const time = clock();
    if (active.length && !anyOk) stamp.textContent = `Update failed at ${time}`;
    else if (anyFailed) stamp.textContent = `Partially updated ${time}`;
    else stamp.textContent = `Updated ${time}`;
  }

  const settled = () => {
    busy = false;
    refreshButton.disabled = false;
    updatedAt = Date.now();
    paintStamp();
  };

  // A refresh never overlaps another: the first load, the timer and the button all go through here.
  async function refresh() {
    if (busy) return;
    busy = true;
    refreshButton.disabled = true;
    await Promise.all(cards.map((c) => c.reload()));
    settled();
  }

  const timer = setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
  const onVisible = () => { if (!document.hidden && Date.now() - updatedAt > REFRESH_MS) refresh(); };
  document.addEventListener('visibilitychange', onVisible);

  root.append(
    pageHead('Overview', stamp, refreshButton),
    h('p', { class: 'muted page-note', text: `Refreshes every ${duration(REFRESH_MS / 1000)} while this tab is open. Culvert metrics are estimates and lag behind the relay.` }),
    h('div', { class: 'card-grid' }, cards.map((c) => c.root)));
  Promise.all(cards.map((c) => c.reload.done)).then(settled);
  return () => {
    clearInterval(timer);
    document.removeEventListener('visibilitychange', onVisible);
    cards.forEach((c) => c.reload.abort());
  };
}
