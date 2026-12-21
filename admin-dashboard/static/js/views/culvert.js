import { culvert } from '../api.js';
import { currentState, navigate, replaceState } from '../router.js';
import {
  badge, button, bytes, callout, card, clear, confirmDialog, dataTable, duration, emptyState, field,
  h, hashChip, HEX64, input, loader, num, pageHead, percent, stat, tabs, toast, words,
} from '../ui.js';

const TABS = [
  ['/culvert/usage', 'Usage'], ['/culvert/health', 'Health'], ['/culvert/instance', 'Instance'],
  ['/culvert/bans', 'Bans'], ['/culvert/limits', 'Limits'],
];
const CAP_LABELS = {
  worker_requests: ['Worker requests', 'requests'],
  durable_object_requests: ['Durable Object requests', 'requests'],
  durable_object_duration: ['Durable Object duration', 'GB-seconds'],
  d1_writes: ['D1 writes', 'writes'],
};

export function mountCulvert(root, { path, state }) {
  const current = TABS.some(([p]) => p === path) ? path : TABS[0][0];
  const views = { '/culvert/usage': usage, '/culvert/health': health, '/culvert/instance': instance, '/culvert/bans': bans, '/culvert/limits': limits };
  const body = h('div', { class: 'stack' });
  root.append(pageHead('Culvert'), tabs(TABS, current, 'Culvert sections'), body);
  views[current](body, state);
}

function usage(body) {
  const holder = h('div', { class: 'stack' });
  const refresh = button('Refresh', { onclick: () => run() });
  body.append(holder);
  const run = loader(holder, 'usage', () => culvert.get('/admin/v1/metrics'), (m) => {
    const lag = h('p', { class: 'muted small', text: `Estimates, not billing figures. They lag by up to ${duration(m.lagSeconds)}. Day: ${m.day} (UTC).` });
    holder.append(
      h('div', { class: 'section-head' }, h('h2', { class: 'section-title', text: 'Today' }), refresh), lag,
      h('div', { class: 'stat-grid' }, stat('Requests', num(m.requests)), stat('Data', bytes(m.bytes)), stat('Active time', duration(m.activeSeconds))),
      card('Daily caps', h('div', { class: 'caps' }, m.caps.map(capRow))),
      card('Busiest instances today',
        callout('The relay has no instance list. Only the 20 busiest instances show here. To open any other instance, paste its token hash on the Instance tab.'),
        m.instances.length ? dataTable([
          { label: 'Instance', primary: true, cell: (r) => hashChip(r.tokenHash, 'token hash') },
          { label: 'Requests', num: true, cell: (r) => num(r.requests) },
          { label: 'Data', num: true, cell: (r) => bytes(r.bytes) },
          { label: 'Active time', num: true, cell: (r) => duration(r.activeSeconds) },
          { label: 'Peak streams', num: true, cell: (r) => num(r.peakStreams) },
          { actions: true, cell: (r) => button('Open instance', { onclick: () => navigate('/culvert/instance', { hash: r.tokenHash }) }) },
        ], m.instances, { caption: 'Busiest instances today' }) : emptyState('No instances have traffic yet today.')));
  }, { rows: 5 });
}

function capRow(cap) {
  const [label, unit] = CAP_LABELS[cap.cap] || [words(cap.cap), 'units'];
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
      h('div', { class: 'stat-grid' },
        stat('Instances seen', num(d.instancesSeenToday)), stat('Instances with traffic', num(d.instancesWithTrafficToday)),
        stat('Listener requests', num(d.listenerRequestsToday))),
      card('Errors today',
        h('p', { class: 'muted small', text: 'Only requests that reached a Durable Object are counted. Percent is of listener requests.' }),
        classes.length ? dataTable([
          { label: 'Error class', primary: true, cell: ([name]) => words(name) },
          { label: 'Count', num: true, cell: ([, count]) => num(count) },
          { label: 'Share', num: true, cell: ([name]) => percent(d.errorPercentToday[name]) },
        ], classes, { caption: 'Errors by class' }) : emptyState('No errors recorded today.')));
  });
}

function instance(body, state) {
  const result = h('div', { class: 'stack' });
  const hash = input({ placeholder: '64 hexadecimal characters', maxlength: 64, inputmode: 'text' });
  const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
  const open = (value) => {
    replaceState({ hash: value });
    loader(result, 'this instance', () => culvert.get(`/admin/v1/instances/${value}`), (data, reload) => renderInstance(result, data, reload), { rows: 4 });
  };
  const submit = button('Open instance', { variant: 'primary', type: 'submit' });
  const form = h('form', { class: 'card stack', novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    const value = hash.value.trim().toLowerCase();
    error.hidden = HEX64.test(value);
    if (!error.hidden) { error.textContent = 'Enter a token hash of 64 hexadecimal characters.'; hash.focus(); return; }
    open(value);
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
  const target = hashChip(d.tokenHash, 'token hash');
  const run = async (job, message) => { await job(); toast(message); reload(); };
  const actions = [];
  if (d.banned) {
    actions.push(button('Lift ban', { variant: 'primary', onclick: async () => {
      await confirmDialog({
        title: 'Lift the ban?', lead: 'The instance can connect and receive listener requests again.', target, confirmLabel: 'Lift ban',
        run: () => run(() => culvert.del(`/admin/v1/bans/tokens/${d.tokenHash}`), 'Ban lifted.'),
      });
    } }));
  } else {
    actions.push(button('Ban token', { variant: 'destructive', onclick: () => banDialog({
      title: 'Ban this token?', lead: 'The instance is refused and its open socket is closed.', target, confirmLabel: 'Ban token',
      call: (reason) => culvert.post(`/admin/v1/bans/tokens/${d.tokenHash}`, { reason }),
      done: () => { toast('Token banned.'); reload(); },
    }) }));
  }
  actions.push(button('Ban its network', { variant: 'destructive-outline', onclick: () => banDialog({
    title: 'Ban the network of this instance?',
    lead: 'Every instance connecting from the same network is refused, not only this one.', target, confirmLabel: 'Ban network',
    call: (reason) => culvert.post(`/admin/v1/bans/networks/from-instance/${d.tokenHash}`, { reason }),
    done: () => { toast('Network banned. Lift it from the Bans tab.'); reload(); },
  }) }));
  clear(container).append(
    card('Instance',
      h('div', { class: 'row-line' }, target, status),
      h('dl', { class: 'facts' },
        h('dt', { text: 'Registered' }), h('dd', { text: d.registeredDay || '-' }),
        h('dt', { text: 'Last connected' }), h('dd', { text: d.lastConnectedDay || '-' })),
      h('div', { class: 'button-row' }, actions),
      h('p', { class: 'muted small', text: 'A network ban cannot be lifted from this page. Lift it from the Bans tab.' })),
    card('Usage today', usageToday ? h('div', { class: 'stat-grid' },
      stat('Requests', num(pick('requests'))), stat('Data', bytes(pick('bytes'))),
      stat('Active time', duration(pick('activeSeconds', 'active_seconds'))), stat('Peak streams', num(pick('peakStreams', 'peak_streams'))))
      : emptyState('No traffic today yet.')),
    limitsCard(d, reload, target));
}

function limitsCard(d, reload, target) {
  const o = d.overrides || {};
  const e = d.effective || {};
  const fields = {
    streams: input({ type: 'number', inputmode: 'numeric', min: 1, value: o.streams ?? '', placeholder: `Default (${num(e.maxStreams)})` }),
    dailyRequests: input({ type: 'number', inputmode: 'numeric', min: 1, value: o.dailyRequests ?? '', placeholder: `Default (${num(e.dailyRequests)})` }),
    dailyBytes: input({ type: 'number', inputmode: 'numeric', min: 1, value: o.dailyBytes ?? '', placeholder: `Default (${bytes(e.dailyBytes)})` }),
  };
  const save = button('Save overrides', { variant: 'primary', type: 'submit' });
  return h('form', { class: 'card stack', novalidate: true, onsubmit: (ev) => {
    ev.preventDefault();
    const payload = {};
    for (const [key, el] of Object.entries(fields)) {
      const raw = el.value.trim();
      if (raw !== '' && !/^[1-9]\d*$/.test(raw)) { toast('Limits must be whole numbers above zero.', 'error'); el.focus(); return; }
      payload[key] = raw === '' ? null : Number(raw);
    }
    confirmDialog({
      title: 'Replace limit overrides?', lead: 'This replaces all three overrides. An empty field returns that limit to the relay default.',
      target, confirmLabel: 'Save overrides',
      run: async () => { await culvert.put(`/admin/v1/instances/${d.tokenHash}/limits`, payload); toast('Overrides saved.'); reload(); },
    });
  } },
  h('h2', { class: 'card-title', text: 'Limits' }),
  h('p', { class: 'muted small', text: `In effect: ${num(e.maxStreams)} streams, ${num(e.dailyRequests)} requests a day, ${bytes(e.dailyBytes)} a day.` }),
  h('div', { class: 'form-grid' },
    field('lim-streams', 'Streams', fields.streams), field('lim-requests', 'Requests a day', fields.dailyRequests),
    field('lim-bytes', 'Bytes a day', fields.dailyBytes)),
  save);
}

function banDialog({ title, lead, target, confirmLabel, call, done }) {
  const reason = input({ maxlength: 200, placeholder: 'takedown, issue 12' });
  let response;
  return confirmDialog({
    title, lead, target, confirmLabel, tone: 'danger',
    body: field('ban-reason', 'Reason (optional)', reason, 'Up to 200 characters. Leave out URLs and hashes.'),
    run: async () => { response = await call(reason.value.trim() || undefined); },
  }).then((ok) => { if (ok) done(response); });
}

function bans(body) {
  const holder = h('div', { class: 'stack' });
  const list = h('div');
  const url = input({ placeholder: 'https://relay.example.com/r/...', type: 'text', inputmode: 'url' });
  const reason = input({ maxlength: 200, placeholder: 'takedown, issue 12' });
  let reload = () => {};
  const form = h('form', { class: 'card stack', novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    if (!url.value.trim()) { toast('Enter the feed address to ban.', 'error'); url.focus(); return; }
    confirmDialog({
      title: 'Ban from a feed URL?', lead: 'The relay finds the instance behind this address and bans its token.',
      target: 'The instance behind the pasted feed address', confirmLabel: 'Ban instance', tone: 'danger',
      run: async () => {
        const res = await culvert.post('/admin/v1/bans/from-url', { url: url.value.trim(), reason: reason.value.trim() || undefined });
        toast(`Token banned. ${res.hash.slice(0, 8)}...`);
        url.value = '';
        reload();
      },
    });
  } },
  h('h2', { class: 'card-title', text: 'Ban from a feed URL' }),
  callout('The dashboard sends this address to the relay and does not store it. It does not strip anything from it, so remove everything after the token before you paste.', 'warning'),
  field('ban-url', 'Feed address', url), field('ban-from-reason', 'Reason (optional)', reason, 'Up to 200 characters. No URLs or hashes.'),
  button('Ban instance', { variant: 'destructive', type: 'submit' }));
  body.append(holder);
  holder.append(form, card('Current bans', list));
  reload = loader(list, 'bans', () => culvert.get('/admin/v1/bans'), (d) => {
    list.append(
      h('p', { class: 'muted small', text: 'Shows the newest 200 bans.' }),
      d.bans.length ? dataTable([
        { label: 'Kind', cell: (b) => badge(b.kind === 'ip' ? 'Network' : 'Token', b.kind === 'ip' ? 'blue' : 'purple') },
        { label: 'Hash', primary: true, cell: (b) => hashChip(b.hash, 'hash') },
        { label: 'Reason', cell: (b) => b.reason || '-' },
        { label: 'Banned', cell: (b) => b.bannedDay },
        { actions: true, cell: (b) => button('Lift ban', { onclick: () => confirmDialog({
          title: `Lift this ${b.kind === 'ip' ? 'network' : 'token'} ban?`,
          lead: 'The banned instances can connect again.', target: hashChip(b.hash, 'hash'), confirmLabel: 'Lift ban',
          run: async () => {
            await culvert.del(`/admin/v1/bans/${b.kind === 'ip' ? 'networks' : 'tokens'}/${b.hash}`);
            toast('Ban lifted.');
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
        title: 'Lift the kill switch?', lead: 'Listeners and connects are accepted again.', target: 'Runtime kill switch', confirmLabel: 'Lift kill switch',
        run: async () => { await culvert.put('/admin/v1/limits/kill-switch', { enabled: false }); toast('Kill switch lifted.'); reload(); },
      }) }) : null)
      : button('Turn on kill switch', { variant: 'destructive', onclick: () => confirmDialog({
        title: 'Turn on the kill switch?', lead: 'Every listener and every connect gets a 429 until you lift it.', target: 'Runtime kill switch',
        confirmLabel: 'Turn on kill switch', tone: 'danger', requireWord: 'stop',
        run: async () => { await culvert.put('/admin/v1/limits/kill-switch', { enabled: true }); toast('Kill switch is on.'); reload(); },
      }) });
    holder.append(
      card('Kill switch',
        h('p', { class: 'row-line' }, h('span', { text: 'Effective state' }), badge(on ? 'On' : 'Off', on ? 'danger' : 'muted')),
        h('dl', { class: 'facts' },
          h('dt', { text: 'Set by deploy variable' }), h('dd', { text: d.killSwitchVar ? 'Yes' : 'No' }),
          h('dt', { text: 'Set at runtime' }), h('dd', { text: d.killSwitchRuntime ? 'Yes' : 'No' })),
        d.killSwitchVar ? callout('A kill switch set by the deploy variable cannot be cleared here. Clear the variable and deploy. Lifting the runtime flag does not restart traffic while the variable is on.', 'warning') : null,
        toggle),
      card('Global limits',
        d.provisional ? callout('These limits are provisional.', 'warning') : null,
        h('div', { class: 'stat-grid' },
          stat('Streams per instance', num(d.maxStreams)), stat('Requests a day', num(d.dailyRequests)),
          stat('Data a day', bytes(d.dailyBytes)), stat('Registrations per network a day', num(d.registrationsPerIpPerDay))),
        h('p', { class: 'muted small', text: 'Global limits and daily caps are set by the relay deployment. The admin API cannot change them.' })));
  }, { rows: 4 });
}
