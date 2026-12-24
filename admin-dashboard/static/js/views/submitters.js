import { adsieve, query } from '../api.js';
import { navigate } from '../router.js';
import {
  badge, button, callout, checkbox, confirmDialog, dataTable, dateTime, emptyState, facts, field,
  h, hashChip, loader, num, pagedTable, select, sentence, shortHash,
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
  holder.append(out);
  const table = pagedTable(out, {
    noun: 'submitters', caption: 'Submitters', key: (s) => s.public_id,
    emptyText: () => (filter.value ? 'No submitters match this filter.' : 'No submitters yet.'),
    fetchPage: async (after) => {
      const res = await adsieve.get(`/admin/submitters${query({ shadowbanned: filter.value, limit: PAGE, after })}`);
      return { items: res.submitters, next: res.next_after };
    },
    columns: [
      { label: 'Submitter', primary: true, cell: (s) => h('span', { class: 'row-line' }, hashChip(s.public_id, 'submitter id'), s.role === 'seed' ? badge('Seed', 'primary') : null) },
      { label: 'Status', cell: (s) => (s.shadowbanned ? badge('Shadowbanned', 'danger') : badge('Active', 'success')) },
      { label: 'Patterns', stacked: true, cell: counts },
      { label: 'Votes', num: true, cell: (s) => num(s.votes_cast) },
      { label: 'First seen', cell: (s) => dateTime(s.first_seen) },
      { actions: true, cell: (s) => button('Open', { 'aria-label': `Open submitter ${shortHash(s.public_id)}`, onclick: () => navigate('/adsieve/submitters', { submitter: s.public_id }) }) },
    ],
  });

  filter.addEventListener('change', table.reload);
  holder.prepend(h('div', { class: 'toolbar' }, field('sb-filter', 'Show', filter)));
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
          { label: 'Pattern', primary: true, cell: (x) => hashChip(x.community_id, 'pattern ID') },
          { label: 'Status', cell: (x) => badge(sentence(x.status), x.status === 'active' ? 'success' : 'muted') },
          { label: 'Created', cell: (x) => dateTime(x.created_at) },
        ], s.submissions, { caption: 'Submissions' }) : emptyState('No submissions yet.')),
      h('section', { class: 'card' },
        h('h2', { class: 'card-title', text: `Votes (${s.votes.length})` }),
        s.votes.length ? dataTable([
          { label: 'Pattern', primary: true, cell: (v) => hashChip(v.community_id, 'pattern ID') },
          { label: 'Vote', cell: (v) => badge(sentence(v.value), v.value === 'down' ? 'danger' : 'muted') },
          { label: 'Reason', cell: (v) => (v.reason ? sentence(v.reason) : '-') },
          { label: 'Flags', cell: (v) => [v.counted ? 'Counted' : 'Not counted', v.hidden ? 'hidden' : null].filter(Boolean).join(', ') },
          { label: 'Created', cell: (v) => dateTime(v.created_at) },
          { label: 'Network', cell: (v) => hashChip(v.ip_hash, 'network hash') },
          { actions: true, cell: (v) => button('Shadowban network', { 'aria-label': `Shadowban network ${shortHash(v.ip_hash)}`, onclick: () => shadowDialog({ kind: 'network', id: v.ip_hash, selectable: true, banned: false }) }) },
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
    facts([['First seen', dateTime(s.first_seen)]]),
    banned ? null : callout('Shadowbanned writes still succeed, but they are stored hidden and never count.'),
    h('div', { class: 'button-row' }, actions));
}

// Ban or lift a shadowban for a submitter or a network hash.
function shadowDialog({ kind, id, banned, selectable = false }) {
  const noun = kind === 'network' ? 'network' : 'submitter';
  const initialLift = Boolean(banned);
  const mode = select([['ban', `Shadowban this ${noun}`], ['lift', `Lift the shadowban on this ${noun}`]], initialLift ? 'lift' : 'ban');
  const optionText = (lift) => (lift ? 'Also publish what was held back' : 'Also remove what they published');
  const { box: option, row: optionLabel } = checkbox('sb-option', optionText(initialLift));
  const confirmProps = (lift) => {
    const label = lift ? 'Lift shadowban' : `Shadowban ${noun}`;
    return {
      label,
      confirmLabel: label,
      tone: lift ? 'primary' : 'danger',
      busyLabel: lift ? 'Lifting...' : 'Banning...',
    };
  };
  let updateConfirm = () => {};
  const sync = () => {
    const lift = mode.value === 'lift';
    optionLabel.lastChild.textContent = optionText(lift);
    option.checked = false;
    updateConfirm(confirmProps(lift));
  };
  mode.addEventListener('change', sync);
  const target = hashChip(id, `${noun} id`);
  return confirmDialog({
    title: 'Change the shadowban?',
    lead: `Writes from this ${noun} keep succeeding but are stored hidden and never count. You can reverse it.`,
    target, ...confirmProps(initialLift),
    body: ({ setConfirm }) => {
      updateConfirm = setConfirm;
      return h('div', { class: 'stack' },
        selectable ? field('sb-mode', 'Action', mode) : h('p', { class: 'muted', text: banned ? 'Action: lift the shadowban.' : 'Action: shadowban.' }),
        optionLabel);
    },
    run: async () => {
      const lift = selectable ? mode.value === 'lift' : banned;
      const path = kind === 'network' ? `/admin/ip-hashes/${id}/shadowban` : `/admin/submitters/${id}/shadowban`;
      const payload = lift ? { banned: false, restore: option.checked } : { banned: true, purge: option.checked };
      return { lift, res: await adsieve.post(path, payload) };
    },
    success: ({ lift, res }) => (lift ? `Shadowban lifted. ${num(res.restored)} restored.` : `Shadowbanned. ${num(res.purged)} removed.`),
  });
}
