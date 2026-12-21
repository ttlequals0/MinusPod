import { adsieve, query } from '../api.js';
import { navigate } from '../router.js';
import {
  badge, button, callout, capitalize, clear, confirmDialog, dataTable, dateTime, emptyState, errorPanel, field,
  h, hashChip, loader, num, select, skeleton, toast, words,
} from '../ui.js';

const PAGE = 50;

export function mountSubmitters(body, state) {
  const holder = h('div', { class: 'stack' });
  body.append(holder);
  if (state?.submitter) detail(holder, state.submitter, () => navigate('/adsieve/submitters'));
  else list(holder);
}

function counts(s) {
  const c = s.submissions;
  return `${num(c.active)} active, ${num(c.hidden)} hidden, ${num(c.removed)} removed, ${num(c.archived)} archived`;
}

function list(holder) {
  const filter = select([['', 'All submitters'], ['true', 'Shadowbanned only'], ['false', 'Not shadowbanned']], '', { id: 'sb-filter' });
  const out = h('div', { class: 'stack' });
  let items = [];
  let next = null;

  async function load(more) {
    if (!more) { items = []; clear(out).append(skeleton(4)); }
    try {
      const res = await adsieve.get(`/admin/submitters${query({ shadowbanned: filter.value, limit: PAGE, after: more ? next : '' })}`);
      items = items.concat(res.submitters);
      next = res.next_after || null;
      render();
    } catch (err) {
      if (more) { render(); out.append(errorPanel(err, 'more submitters', () => load(true))); } else clear(out).append(errorPanel(err, 'submitters', () => load(false)));
    }
  }

  function render() {
    clear(out);
    if (!items.length) { out.append(emptyState(filter.value ? 'No submitters match this filter.' : 'No submitters yet.')); return; }
    out.append(dataTable([
      { label: 'Submitter', primary: true, cell: (s) => h('span', { class: 'row-line' }, hashChip(s.public_id, 'submitter id'), s.role === 'seed' ? badge('Seed', 'primary') : null) },
      { label: 'Status', cell: (s) => (s.shadowbanned ? badge('Shadowbanned', 'danger') : badge('Active', 'success')) },
      { label: 'Patterns', cell: counts },
      { label: 'Votes', num: true, cell: (s) => num(s.votes_cast) },
      { label: 'First seen', cell: (s) => dateTime(s.first_seen) },
      { actions: true, cell: (s) => button('Open', { 'aria-label': `Open submitter ${s.public_id.slice(0, 8)}`, onclick: () => navigate('/adsieve/submitters', { submitter: s.public_id }) }) },
    ], items, { caption: 'Submitters' }));
    if (next) {
      const more = button('Load more', { onclick: async () => { more.disabled = true; await load(true); } });
      out.append(h('div', { class: 'center' }, more));
    }
  }

  filter.addEventListener('change', () => load(false));
  holder.append(h('div', { class: 'toolbar' }, field('sb-filter', 'Show', filter)), out);
  load(false);
}

function detail(holder, id, back) {
  const head = h('div', { class: 'button-row' }, button('Back to submitters', { onclick: back }));
  const out = h('div', { class: 'stack' });
  holder.append(head, out);
  loader(out, 'this submitter', () => adsieve.get(`/admin/submitters/${id}`), (s, reload) => {
    const banned = s.shadowbanned;
    out.append(
      card('Submitter', s, banned, reload),
      h('section', { class: 'card' },
        h('h2', { class: 'card-title', text: `Submissions (${s.submissions.length})` }),
        s.submissions.length ? dataTable([
          { label: 'Pattern', primary: true, cell: (x) => hashChip(x.community_id, 'pattern id') },
          { label: 'Status', cell: (x) => badge(capitalize(x.status), x.status === 'active' ? 'success' : 'muted') },
          { label: 'Created', cell: (x) => dateTime(x.created_at) },
        ], s.submissions, { caption: 'Submissions' }) : emptyState('No submissions yet.')),
      h('section', { class: 'card' },
        h('h2', { class: 'card-title', text: `Votes (${s.votes.length})` }),
        s.votes.length ? dataTable([
          { label: 'Pattern', primary: true, cell: (v) => hashChip(v.community_id, 'pattern id') },
          { label: 'Vote', cell: (v) => badge(capitalize(v.value), v.value === 'down' ? 'danger' : 'muted') },
          { label: 'Reason', cell: (v) => (v.reason ? capitalize(words(v.reason)) : '-') },
          { label: 'Flags', cell: (v) => [v.counted ? 'Counted' : 'Not counted', v.hidden ? 'hidden' : null].filter(Boolean).join(', ') },
          { label: 'Created', cell: (v) => dateTime(v.created_at) },
          { label: 'Network', cell: (v) => hashChip(v.ip_hash, 'network hash') },
          { actions: true, cell: (v) => button('Network', { 'aria-label': `Shadowban network ${v.ip_hash.slice(0, 8)}`, onclick: () => shadowDialog({ kind: 'network', id: v.ip_hash, selectable: true, banned: false }) }) },
        ], s.votes, { caption: 'Votes' }) : emptyState('No votes yet.')));
  }, { rows: 5 });
}

function card(title, s, banned, reload) {
  const actions = [
    button('View patterns', { onclick: () => navigate('/adsieve/patterns', { submitter: s.public_id }) }),
    button(banned ? 'Lift shadowban' : 'Shadowban', {
      variant: banned ? 'primary' : 'destructive',
      onclick: async () => { if (await shadowDialog({ kind: 'submitter', id: s.public_id, banned })) reload(); },
    }),
  ];
  return h('section', { class: 'card' },
    h('h2', { class: 'card-title', text: title }),
    h('div', { class: 'row-line' }, hashChip(s.public_id, 'submitter id'), banned ? badge('Shadowbanned', 'danger') : badge('Active', 'success'), s.role === 'seed' ? badge('Seed', 'primary') : null),
    h('dl', { class: 'facts' }, h('dt', { text: 'First seen' }), h('dd', { text: dateTime(s.first_seen) })),
    banned ? null : callout('Shadowbanned writes still succeed, but they are stored hidden and never count.'),
    h('div', { class: 'button-row' }, actions));
}

// Ban or lift a shadowban for a submitter or a network hash.
function shadowDialog({ kind, id, banned, selectable = false }) {
  const noun = kind === 'network' ? 'network' : 'submitter';
  const mode = select([['ban', `Shadowban this ${noun}`], ['lift', `Lift the shadowban on this ${noun}`]], banned ? 'lift' : 'ban');
  const option = h('input', { type: 'checkbox', id: 'sb-option' });
  const optionLabel = h('label', { class: 'check', for: 'sb-option' }, option, h('span'));
  const sync = () => {
    optionLabel.lastChild.textContent = mode.value === 'ban' ? 'Also remove what they published' : 'Also publish what was held back';
    option.checked = false;
  };
  mode.addEventListener('change', sync);
  sync();
  const target = hashChip(id, `${noun} id`);
  return confirmDialog({
    title: 'Change the shadowban?',
    lead: `Writes from this ${noun} keep succeeding but are stored hidden and never count. You can reverse it.`,
    target, confirmLabel: 'Apply', tone: 'danger',
    body: h('div', { class: 'stack' }, selectable ? field('sb-mode', 'Action', mode) : h('p', { class: 'muted', text: banned ? 'Action: lift the shadowban.' : 'Action: shadowban.' }), optionLabel),
    run: async () => {
      const lift = selectable ? mode.value === 'lift' : banned;
      const path = kind === 'network' ? `/admin/ip-hashes/${id}/shadowban` : `/admin/submitters/${id}/shadowban`;
      const payload = lift ? { banned: false, restore: option.checked } : { banned: true, purge: option.checked };
      const res = await adsieve.post(path, payload);
      toast(lift ? `Shadowban lifted. ${num(res.restored)} restored.` : `Shadowbanned. ${num(res.purged)} removed.`);
    },
  });
}
