import { culvert } from '../api.js';
import { cloudflareUsage } from './cloudflare.js';
import { currentState, navigate, replaceState } from '../router.js';
import {
  badge, button, bytes, callout, capInfo, card, clear, clearFieldError, confirmDialog, dataTable, duration, emptyState, errorLine, facts, field,
  h, hashChip, HEX64, input, loader, num, percent, readHash, sentence, setFieldError, shortHash, stat, statGrid, tabbedPage, whileBusy,
} from '../ui.js';

const TABS = [
  ['/culvert/usage', 'Usage'], ['/culvert/cloudflare', 'Cloudflare usage'], ['/culvert/health', 'Health'], ['/culvert/instance', 'Instance'],
  ['/culvert/bans', 'Bans'], ['/culvert/limits', 'Limits'],
];

export function mountCulvert(root, ctx) {
  tabbedPage(root, {
    title: 'Culvert', label: 'Culvert sections', items: TABS,
    views: { '/culvert/usage': usage, '/culvert/cloudflare': cloudflareUsage, '/culvert/health': health, '/culvert/instance': instance, '/culvert/bans': bans, '/culvert/limits': limits },
  }, ctx);
}

function usage(body) {
  const holder = h('div', { class: 'stack' });
  const refresh = button('Refresh', { onclick: () => run() });
  body.append(h('div', { class: 'section-head' }, h('h2', { class: 'section-title', text: 'Today' }), refresh), holder);
  const run = loader(holder, 'usage', (signal) => whileBusy(refresh, async () => {
    const [m, registered] = await Promise.all([
      culvert.get('/admin/v1/metrics', signal),
      // The registered count is optional: a failed health fetch must not hide usage.
      culvert.get('/admin/v1/health', signal).catch(() => null),
    ]);
    return { m, registered };
  }), ({ m, registered }) => {
    const lag = h('p', { class: 'muted small', text: `Estimates, not billing figures. They lag by up to ${duration(m.lagSeconds)}. Day: ${m.day} (UTC).` });
    holder.append(
      lag,
      statGrid([
        stat('Instances registered', num(registered?.instancesTotal), registered ? undefined : 'Could not be loaded'),
        stat('Relayed requests', num(m.requests)), stat('Data', bytes(m.bytes)), stat('Active time', duration(m.activeSeconds)),
      ], 4),
      card('Daily caps', h('div', { class: 'caps' }, m.caps.map(capRow))),
      card('Busiest instances today',
        callout('The relay has no instance list. Only the 20 busiest instances show here. To open any other instance, paste its token hash on the Instance tab.'),
        m.instances.length ? dataTable([
          { label: 'Instance', primary: true, cell: (r) => hashChip(r.tokenHash, 'token hash') },
          { label: 'Requests', num: true, cell: (r) => num(r.requests) },
          { label: 'Data', num: true, cell: (r) => bytes(r.bytes) },
          { label: 'Active time', num: true, cell: (r) => duration(r.activeSeconds) },
          { label: 'Peak streams', num: true, cell: (r) => num(r.peakStreams) },
          { actions: true, cell: (r) => button('Open instance', { 'aria-label': `Open instance ${shortHash(r.tokenHash)}`, onclick: () => navigate('/culvert/instance', { hash: r.tokenHash }) }) },
        ], m.instances, { caption: 'Busiest instances today' }) : emptyState('No instances have traffic yet today.')));
  }, { rows: 5 });
}

function capRow(cap) {
  const [label, unit] = capInfo(cap.cap);
  const level = cap.percent >= 90 ? 'high' : cap.percent >= 80 ? 'warn' : 'ok';
  const id = `cap-${cap.cap}`;
  return h('div', { class: 'cap' },
    h('div', { class: 'cap-head' },
      h('label', { for: id, text: label }),
      h('strong', { class: 'tabular', text: percent(cap.percent) })),
    h('progress', { id, class: `meter meter-${level}`, max: 100, value: Math.min(100, cap.percent) }),
    h('p', { class: 'muted small tabular', text: `${num(cap.used)} of ${num(cap.limit)} ${unit}` }));
}

function health(body) {
  const holder = h('div', { class: 'stack' });
  body.append(holder);
  loader(holder, 'health', () => culvert.get('/admin/v1/health'), (d) => {
    const classes = Object.entries(d.errorsToday).sort((a, b) => b[1] - a[1]);
    holder.append(
      h('p', { class: 'muted small', text: `Day ${d.day} (UTC). Version ${d.version}, ${d.environment}. Counts lag slightly behind the relay.` }),
      statGrid([
        stat('Instances registered', num(d.instancesTotal)), stat('Instances seen', num(d.instancesSeenToday)),
        stat('Instances with traffic', num(d.instancesWithTrafficToday)),
        stat('Listener requests', num(d.listenerRequestsToday), 'Relayed plus refused (offline, limited)'),
      ], 4),
      card('Errors today',
        h('p', { class: 'muted small', text: 'Only requests that reached a Durable Object are counted. Percent is of listener requests.' }),
        classes.length ? dataTable([
          { label: 'Error class', primary: true, cell: ([name]) => sentence(name) },
          { label: 'Count', num: true, cell: ([, count]) => num(count) },
          { label: 'Share', num: true, cell: ([name]) => percent(d.errorPercentToday[name]) },
        ], classes, { caption: 'Errors by class' }) : emptyState('No errors recorded today.')));
  });
}

function instance(body, state) {
  const result = h('div', { class: 'stack' });
  const hash = input({ placeholder: '64 hexadecimal characters', maxlength: 64, inputmode: 'text' });
  const error = errorLine();
  let looked = '';
  const run = loader(result, 'this instance', (signal) => culvert.get(`/admin/v1/instances/${looked}`, signal),
    (data, reload) => renderInstance(result, data, reload), { rows: 4, immediate: false });
  const open = (value) => {
    replaceState({ hash: value });
    looked = value;
    run();
  };
  const submit = button('Open instance', { variant: 'primary', type: 'submit' });
  const form = h('form', { class: 'card stack', novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    const value = readHash(hash, error, 'token hash');
    if (value) open(value);
  } },
  h('h2', { class: 'card-title', text: 'Find an instance' }),
  callout('The relay has no instance list. Paste a token hash here, or open one of the busiest instances from the Usage tab.'),
  field('instance-hash', 'Token hash', hash), error, submit);
  body.append(form, result);
  const given = state?.hash || currentState()?.hash;
  if (given && HEX64.test(given)) { hash.value = given; open(given); }
}

function renderInstance(container, d, reload) {
  const status = d.expired ? badge('Expired', 'warning') : d.banned ? badge('Banned', 'danger') : badge('Active', 'success');
  const usageToday = d.usageToday;
  const pick = (a, b) => usageToday?.[a] ?? usageToday?.[b];
  const chip = () => hashChip(d.tokenHash, 'token hash');
  const actions = [];
  if (d.banned) {
    actions.push(button('Lift ban', { variant: 'primary', onclick: () => confirmDialog({
      title: 'Lift the ban?', lead: 'The instance can connect and receive listener requests again.', target: chip(), confirmLabel: 'Lift ban', busyLabel: 'Lifting...',
      success: 'Ban lifted.',
      run: async () => { await culvert.del(`/admin/v1/bans/tokens/${d.tokenHash}`); reload(); },
    }) }));
  } else {
    actions.push(button('Ban token', { variant: 'destructive', onclick: () => banDialog({
      title: 'Ban this token?', lead: 'The instance is refused and its open socket is closed.', target: chip(), confirmLabel: 'Ban token', busyLabel: 'Banning...',
      path: `/admin/v1/bans/tokens/${d.tokenHash}`, success: 'Token banned.', reload,
    }) }));
  }
  actions.push(button('Ban its network', { variant: 'destructive-outline', onclick: () => banDialog({
    title: 'Ban the network of this instance?',
    lead: 'Every instance connecting from the same network is refused, not only this one.', target: chip(), confirmLabel: 'Ban network', busyLabel: 'Banning...',
    path: `/admin/v1/bans/networks/from-instance/${d.tokenHash}`, success: 'Network banned. Lift it from the Bans tab.', reload,
  }) }));
  clear(container).append(
    card('Instance',
      h('div', { class: 'row-line' }, chip(), status),
      facts([['Registered', d.registeredDay], ['Last connected', d.lastConnectedDay]]),
      h('div', { class: 'button-row' }, actions),
      h('p', { class: 'muted small', text: 'A network ban cannot be lifted from this page. Lift it from the Bans tab.' })),
    card('Usage today', usageToday ? statGrid([
      stat('Requests', num(pick('requests'))), stat('Data', bytes(pick('bytes'))),
      stat('Active time', duration(pick('activeSeconds', 'active_seconds'))), stat('Peak streams', num(pick('peakStreams', 'peak_streams'))),
    ], 4)
      : emptyState('No traffic yet today.')),
    limitsCard(d, reload, chip));
}

function limitsCard(d, reload, chip) {
  const o = d.overrides || {};
  const e = d.effective || {};
  const fields = {
    streams: input({ type: 'number', inputmode: 'numeric', min: 1, value: o.streams ?? '', placeholder: `Default (${num(e.maxStreams)})` }),
    dailyRequests: input({ type: 'number', inputmode: 'numeric', min: 1, value: o.dailyRequests ?? '', placeholder: `Default (${num(e.dailyRequests)})` }),
    dailyBytes: input({ type: 'number', inputmode: 'numeric', min: 1, value: o.dailyBytes ?? '', placeholder: `Default (${bytes(e.dailyBytes)})` }),
  };
  const error = errorLine();
  const clearErrors = () => Object.values(fields).forEach((el) => clearFieldError(el, error));
  Object.values(fields).forEach((el) => el.addEventListener('input', clearErrors));
  const save = button('Save overrides', { variant: 'primary', type: 'submit' });
  return h('form', { class: 'card stack', novalidate: true, onsubmit: (ev) => {
    ev.preventDefault();
    clearErrors();
    const payload = {};
    for (const [key, el] of Object.entries(fields)) {
      const raw = el.value.trim();
      if (raw !== '' && !/^[1-9]\d*$/.test(raw)) {
        setFieldError(el, error, 'Limits must be whole numbers above zero.');
        el.focus();
        return;
      }
      payload[key] = raw === '' ? null : Number(raw);
    }
    confirmDialog({
      title: 'Replace limit overrides?', lead: 'This replaces all three overrides. An empty field returns that limit to the relay default.',
      target: chip(), confirmLabel: 'Save overrides', busyLabel: 'Saving...', success: 'Overrides saved.',
      run: async () => { await culvert.put(`/admin/v1/instances/${d.tokenHash}/limits`, payload); reload(); },
    });
  } },
  h('h2', { class: 'card-title', text: 'Limits' }),
  h('p', { class: 'muted small', text: `In effect: ${num(e.maxStreams)} streams, ${num(e.dailyRequests)} requests a day, ${bytes(e.dailyBytes)} a day.` }),
  h('div', { class: 'form-grid' },
    field('lim-streams', 'Streams', fields.streams), field('lim-requests', 'Requests a day', fields.dailyRequests),
    field('lim-bytes', 'Bytes a day', fields.dailyBytes)),
  error,
  save);
}

function banDialog({ title, lead, target, confirmLabel, busyLabel, path, success, reload }) {
  const reason = input({ maxlength: 200, placeholder: 'takedown, issue 12' });
  return confirmDialog({
    title, lead, target, confirmLabel, busyLabel, success, tone: 'danger',
    body: field('ban-reason', 'Reason (optional)', reason, 'Up to 200 characters. Leave out URLs and hashes.'),
    run: async () => { await culvert.post(path, { reason: reason.value.trim() || undefined }); reload(); },
  });
}

function bans(body) {
  const holder = h('div', { class: 'stack' });
  const list = h('div');
  const url = input({ placeholder: 'https://relay.example.com/r/...', type: 'text', inputmode: 'url' });
  const reason = input({ maxlength: 200, placeholder: 'takedown, issue 12' });
  const error = errorLine();
  let reload = () => {};
  const form = h('form', { class: 'card stack', novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    clearFieldError(url, error);
    if (!url.value.trim()) {
      setFieldError(url, error, 'Enter the feed address to ban.');
      url.focus();
      return;
    }
    confirmDialog({
      title: 'Ban from a feed URL?', lead: 'The relay finds the instance behind this address and bans its token.',
      target: 'The instance behind the pasted feed address', confirmLabel: 'Ban instance', busyLabel: 'Banning...', tone: 'danger',
      success: (res) => `Token banned. ${shortHash(res.hash)}`,
      run: async () => {
        const res = await culvert.post('/admin/v1/bans/from-url', { url: url.value.trim(), reason: reason.value.trim() || undefined });
        url.value = '';
        reload();
        return res;
      },
    });
  } },
  h('h2', { class: 'card-title', text: 'Ban from a feed URL' }),
  callout('The dashboard forwards this address to the relay without storing or trimming it. Remove everything after the token before pasting.', 'warning'),
  field('ban-url', 'Feed address', url), field('ban-from-reason', 'Reason (optional)', reason, 'Up to 200 characters. No URLs or hashes.'),
  error,
  button('Ban instance', { variant: 'destructive', type: 'submit' }));
  body.append(holder);
  holder.append(form, card('Current bans', list));
  reload = loader(list, 'bans', () => culvert.get('/admin/v1/bans'), (d) => {
    list.append(
      h('p', { class: 'muted small', text: 'Shows the newest 200 bans.' }),
      d.bans.length ? dataTable([
        { label: 'Kind', cell: (b) => badge(b.kind === 'ip' ? 'Network' : 'Token', b.kind === 'ip' ? 'blue' : 'purple') },
        { label: 'Hash', primary: true, cell: (b) => hashChip(b.hash, 'hash') },
        { label: 'Reason', stacked: true, cell: (b) => b.reason || '-' },
        { label: 'Banned', cell: (b) => b.bannedDay },
        { actions: true, cell: (b) => button('Lift ban', { 'aria-label': `Lift ban ${shortHash(b.hash)}`, onclick: () => confirmDialog({
          title: `Lift this ${b.kind === 'ip' ? 'network' : 'token'} ban?`,
          lead: 'The banned instances can connect again.', target: hashChip(b.hash, 'hash'), confirmLabel: 'Lift ban', busyLabel: 'Lifting...',
          success: 'Ban lifted.',
          run: async () => {
            await culvert.del(`/admin/v1/bans/${b.kind === 'ip' ? 'networks' : 'tokens'}/${b.hash}`);
            reload();
          },
        }) }) },
      ], d.bans, { caption: 'Bans' }) : emptyState('No bans yet.'));
  });
}

function limits(body) {
  const holder = h('div', { class: 'stack' });
  body.append(holder);
  const reload = loader(holder, 'limits', () => culvert.get('/admin/v1/limits'), (d) => {
    const on = d.killSwitch;
    const toggle = on
      ? (d.killSwitchRuntime ? button('Lift kill switch', { variant: 'primary', onclick: () => confirmDialog({
        title: 'Lift the kill switch?', lead: 'Listener requests and instance connections are accepted again.', target: 'Runtime kill switch', confirmLabel: 'Lift kill switch', busyLabel: 'Lifting...', success: 'Kill switch lifted.',
        run: async () => { await culvert.put('/admin/v1/limits/kill-switch', { enabled: false }); reload(); },
      }) }) : null)
      : button('Turn on kill switch', { variant: 'destructive', onclick: () => confirmDialog({
        title: 'Turn on the kill switch?', lead: 'This stops all traffic on the relay, for every instance, until you lift it. To stop one instance or one network, ban it on the Bans tab or from its Instance page instead.', target: 'Runtime kill switch',
        confirmLabel: 'Turn on kill switch', busyLabel: 'Turning on...', tone: 'danger', requireWord: 'stop', success: 'Kill switch is on.',
        run: async () => { await culvert.put('/admin/v1/limits/kill-switch', { enabled: true }); reload(); },
      }) });
    holder.append(
      card('Kill switch',
        h('p', { class: 'row-line' }, h('span', { text: 'Effective state' }), badge(on ? 'On' : 'Off', on ? 'danger' : 'muted')),
        facts([['Set by deploy variable', d.killSwitchVar ? 'Yes' : 'No'], ['Set at runtime', d.killSwitchRuntime ? 'Yes' : 'No']]),
        h('p', { class: 'muted small', text: 'The kill switch stops all traffic on the relay, for every instance. To stop one instance or one network, ban it on the Bans tab or from its Instance page.' }),
        h('p', { class: 'muted small', text: 'This page changes only the runtime flag. A switch set by the deploy variable can only be cleared by a deploy.' }),
        d.killSwitchVar ? callout('The deploy variable is on. Clear the variable and deploy. Lifting the runtime flag does not restart traffic while the variable is on.', 'warning') : null,
        toggle),
      card('Global limits',
        d.provisional ? callout('These limits are provisional.', 'warning') : null,
        statGrid([
          stat('Streams per instance', num(d.maxStreams)), stat('Requests a day', num(d.dailyRequests)),
          stat('Data a day', bytes(d.dailyBytes)), stat('Registrations per network a day', num(d.registrationsPerIpPerDay)),
        ], 4),
        h('p', { class: 'muted small', text: 'Global limits and daily caps are set by the relay deployment. The admin API cannot change them.' })));
  }, { rows: 4 });
}
