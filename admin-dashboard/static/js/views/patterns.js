import { adsieve, query } from '../api.js';
import { currentState, navigate } from '../router.js';
import {
  append, badge, button, callout, capitalize, clear, confirmDialog, dataTable, dateTime, emptyState, errorPanel, field, FormError,
  h, hashChip, HEX64, input, modal, num, select, skeleton, toast, UUID, words,
} from '../ui.js';

const STATUSES = ['active', 'hidden', 'removed', 'archived'];
const MATCHES = ['exact', 'alias', 'fuzzy', 'unknown'];
const CATEGORIES = ['sponsor', 'cross_promo', 'self_promo', 'interaction', 'intro', 'outro', 'recap'];
const REMOVE_REASONS = [['takedown', 'Takedown'], ['duplicate', 'Duplicate'], ['abuse', 'Abuse'], ['other', 'Other']];
const STATUS_TONE = { active: 'success', hidden: 'warning', removed: 'danger', archived: 'muted' };
const PAGE = 50;

const option = (list, any) => [['', any], ...list.map((v) => [v, capitalize(words(v))])];
const excerpt = (text) => (text.length > 140 ? `${text.slice(0, 140)}...` : text);

export function mountPatterns(body, state) {
  const status = select(option(STATUSES, 'Any status'), '', { id: 'f-status' });
  const match = select(option(MATCHES, 'Any match'), '', { id: 'f-match' });
  const submitter = input({ placeholder: '64 hexadecimal characters' });
  const downvoted = input({ type: 'number', inputmode: 'numeric', min: 1, max: 90, placeholder: '1 to 90' });
  const list = h('div', { class: 'stack' });
  const initial = state?.submitter || currentState()?.submitter;
  if (initial) submitter.value = initial;

  let items = [];
  let next = null;
  let filters = {};

  const apply = () => {
    const sub = submitter.value.trim().toLowerCase();
    if (sub && !HEX64.test(sub)) { toast('The submitter must be 64 hexadecimal characters.', 'error'); submitter.focus(); return; }
    filters = { status: status.value, sponsor_match: match.value, submitter: sub, downvoted_within_days: downvoted.value.trim() };
    items = [];
    next = null;
    load(false);
  };
  const reset = () => { status.value = ''; match.value = ''; submitter.value = ''; downvoted.value = ''; apply(); };

  const filterForm = h('form', { class: 'filters', onsubmit: (e) => { e.preventDefault(); apply(); } },
    field('f-status', 'Status', status), field('f-match', 'Sponsor match', match),
    field('f-submitter', 'Submitter', submitter), field('f-down', 'Downvoted in the last (days)', downvoted),
    h('div', { class: 'button-row' }, button('Apply filters', { variant: 'primary', type: 'submit' }), button('Clear filters', { onclick: reset })));
  const details = h('details', { class: 'filter-box' }, h('summary', { class: 'btn btn-secondary', text: 'Filters' }), filterForm);
  const wide = matchMedia('(min-width: 768px)');
  const syncOpen = () => { details.open = wide.matches; };
  syncOpen();
  wide.addEventListener('change', syncOpen);

  async function load(more) {
    if (!more) clear(list).append(skeleton(4));
    try {
      const res = await adsieve.get(`/admin/patterns${query({ ...filters, limit: PAGE, after: more ? next : '' })}`);
      items = more ? items.concat(res.patterns) : res.patterns;
      next = res.next_after || null;
      render();
    } catch (err) {
      if (more) { render(); list.append(errorPanel(err, 'more patterns', () => load(true))); } else clear(list).append(errorPanel(err, 'patterns', () => load(false)));
    }
  }

  function render() {
    clear(list);
    if (!items.length) {
      list.append(emptyState(Object.values(filters).some(Boolean) ? 'No patterns match these filters.' : 'No patterns yet.'));
      return;
    }
    list.append(
      h('p', { class: 'muted small', role: 'status', text: `${num(items.length)} patterns loaded${next ? ', more available' : ''}.` }),
      dataTable([
        { label: 'Sponsor', primary: true, cell: (p) => p.sponsor || 'No sponsor' },
        { label: 'Status', cell: (p) => badge(capitalize(p.status), STATUS_TONE[p.status]) },
        { label: 'Category', cell: (p) => badge(capitalize(words(p.category || 'sponsor')), 'blue') },
        { label: 'Text', stacked: true, cell: (p) => h('span', { class: 'clamp', text: excerpt(p.text_template) }) },
        { label: 'Votes', num: true, cell: (p) => `${num(p.upvotes)} up, ${num(p.downvotes)} down` },
        { label: 'Created', cell: (p) => dateTime(p.created_at) },
        { actions: true, cell: (p) => button('Open', { 'aria-label': `Open pattern ${p.sponsor || 'without sponsor'}`, onclick: () => openPattern(p) }) },
      ], items, { caption: 'Patterns' }));
    if (next) {
      const more = button('Load more', { onclick: async () => { more.disabled = true; await load(true); } });
      list.append(h('div', { class: 'center' }, more));
    }
  }

  function replaceItem(updated) {
    items = items.map((p) => (p.community_id === updated.community_id ? updated : p));
    render();
  }

  function openPattern(pattern) {
    const view = h('div', { class: 'stack' });
    const close = button('Close', { variant: 'secondary' });
    const dialog = modal({ title: pattern.sponsor ? `Pattern: ${pattern.sponsor}` : 'Pattern', body: view, footer: close, wide: true });
    close.addEventListener('click', () => dialog.close());
    const update = (p) => { replaceItem(p); fill(p); };
    const fill = (p) => append(clear(view), patternDetail(p, update, dialog));
    fill(pattern);
  }

  body.append(details, list);
  load(false);
  return () => wide.removeEventListener('change', syncOpen);
}

function row(label, value) {
  return [h('dt', { text: label }), h('dd', {}, value ?? '-')];
}

function patternDetail(p, update, dialog) {
  const target = hashChip(p.community_id, 'pattern id');
  const act = async (config, call, message) => {
    const ok = await confirmDialog({ ...config, target, run: async () => { const res = await call(); update(res.pattern); } });
    if (ok) toast(message);
  };
  const base = `/admin/patterns/${p.community_id}`;
  const actions = [];
  if (p.status === 'removed') {
    actions.push(button('Restore', { variant: 'primary', onclick: () => act({
      title: 'Restore this pattern?', lead: 'It is published again, its counted strikes are cleared and it is locked.', confirmLabel: 'Restore pattern',
    }, () => adsieve.post(`${base}/restore`), 'Pattern restored.') }));
  } else {
    actions.push(button('Remove', { variant: 'destructive-outline', onclick: () => removeDialog(p, target, update) }));
  }
  actions.push(button(p.locked ? 'Unlock' : 'Lock', { onclick: () => act(p.locked
    ? { title: 'Unlock this pattern?', lead: 'Downvotes can count as strikes against it again.', confirmLabel: 'Unlock pattern' }
    : { title: 'Lock this pattern?', lead: 'It becomes immune to strikes until you unlock it.', confirmLabel: 'Lock pattern' },
  () => (p.locked ? adsieve.del(`${base}/lock`) : adsieve.post(`${base}/lock`)), p.locked ? 'Pattern unlocked.' : 'Pattern locked.') }));
  actions.push(button('Correct', { onclick: () => correctDialog(p, target, update) }));
  actions.push(button('Link', { onclick: () => linkDialog(p, target, update) }));
  if (p.submitter) {
    actions.push(button('Submitter', { onclick: () => { dialog.close(); navigate('/adsieve/submitters', { submitter: p.submitter }); } }));
  }
  const takedown = p.removal_reason === 'takedown';
  return [
    h('div', { class: 'badge-row' },
      badge(capitalize(p.status), STATUS_TONE[p.status]), p.locked ? badge('Locked', 'primary') : null,
      badge(`${capitalize(words(p.tier))} tier`, 'muted'), badge(`Match: ${p.sponsor_match}`, 'muted')),
    takedown ? callout('This pattern was removed by takedown. Its text is deleted and it cannot be restored.', 'warning') : null,
    h('div', { class: 'action-grid' }, actions),
    h('dl', { class: 'facts' },
      row('Pattern id', hashChip(p.community_id, 'pattern id')),
      row('Sponsor', p.sponsor), row('Aliases', p.sponsor_aliases.length ? p.sponsor_aliases.join(', ') : '-'),
      row('Category', capitalize(words(p.category || 'sponsor'))), row('Language', p.source_language),
      row('Votes', `${num(p.upvotes)} up, ${num(p.downvotes)} down, ${num(p.counted_strikes)} counted strikes`),
      row('Average length', p.avg_duration === null ? '-' : `${p.avg_duration} s`),
      row('Removal reason', p.removal_reason ? capitalize(p.removal_reason) : '-'),
      row('Created', dateTime(p.created_at)), row('Last confirmed', dateTime(p.last_confirmed_at)),
      row('Submitter', hashChip(p.submitter, 'submitter id')),
      row('Show', p.show_hash ? hashChip(p.show_hash, 'show hash') : '-'),
      row('Network', p.network_id), row('Ad platform', p.ad_platform_id),
      row('Variant of', p.variant_of ? hashChip(p.variant_of, 'pattern id') : '-'),
      row('Text hash', hashChip(p.canonical_hash, 'text hash'))),
    h('h3', { class: 'sub-title', text: 'Text' }),
    h('pre', { class: 'pattern-text', text: p.text_template || 'The text was deleted.' }),
    variants('Intro variants', p.intro_variants), variants('Outro variants', p.outro_variants),
  ];
}

function variants(title, list) {
  if (!list.length) return null;
  return h('div', {}, h('h3', { class: 'sub-title', text: title }), h('ul', { class: 'plain' }, list.map((t) => h('li', {}, h('pre', { class: 'pattern-text', text: t })))));
}

function removeDialog(p, target, update) {
  const reason = select(REMOVE_REASONS, 'abuse', { id: 'rm-reason' });
  const note = h('textarea', { class: 'textarea', maxlength: 500, rows: 3 });
  const lead = h('p', { class: 'hint' });
  const syncLead = () => { lead.textContent = reason.value === 'takedown' ? 'A takedown deletes the pattern text and keeps only its hash. It cannot be undone.' : 'The pattern is unpublished and its text is kept so it cannot be submitted again.'; };
  reason.addEventListener('change', syncLead);
  syncLead();
  return confirmDialog({
    title: 'Remove this pattern?', lead: 'The pattern stops syncing to clients.', target, confirmLabel: 'Remove pattern', tone: 'danger',
    body: h('div', { class: 'stack' }, field('rm-reason', 'Reason', reason), lead, field('rm-note', 'Note (optional)', note, 'Up to 500 characters.')),
    run: async () => {
      const res = await adsieve.post(`/admin/patterns/${p.community_id}/remove`, { reason: reason.value, note: note.value.trim() || undefined });
      update(res.pattern);
      toast('Pattern removed.');
    },
  });
}

function correctDialog(p, target, update) {
  const sponsor = input({ maxlength: 60, value: p.sponsor || '' });
  const category = select(CATEGORIES.map((c) => [c, capitalize(words(c))]), p.category || 'sponsor');
  return confirmDialog({
    title: 'Correct this pattern?', lead: 'Changes the sponsor name or category in place. Syncing clients receive the correction.', target, confirmLabel: 'Save correction',
    body: h('div', { class: 'stack' },
      field('co-sponsor', 'Sponsor', sponsor, 'Leave empty to clear the sponsor.'), field('co-category', 'Category', category)),
    run: async () => {
      const payload = {};
      if (sponsor.value.trim() !== (p.sponsor || '')) payload.sponsor = sponsor.value.trim() || null;
      if (category.value !== (p.category || 'sponsor')) payload.category = category.value;
      if (!Object.keys(payload).length) throw new FormError('Change the sponsor or the category first.');
      const res = await adsieve.post(`/admin/patterns/${p.community_id}/correct`, payload);
      update(res.pattern);
      toast('Correction saved.');
    },
  });
}

function linkDialog(p, target, update) {
  const kind = select([['duplicate', 'Duplicate of'], ['variant', 'Variant of']], 'duplicate');
  const to = input({ placeholder: 'Pattern id of the other pattern' });
  const drop = h('input', { type: 'checkbox', id: 'ln-remove' });
  return confirmDialog({
    title: 'Link this pattern?', lead: 'Marks this pattern as a duplicate or variant of another pattern with the same sponsor and language.', target, confirmLabel: 'Link pattern',
    body: h('div', { class: 'stack' },
      field('ln-kind', 'Relationship', kind), field('ln-target', 'Other pattern', to),
      h('label', { class: 'check', for: 'ln-remove' }, drop, 'Remove this pattern after linking (duplicates only)')),
    run: async () => {
      const id = to.value.trim().toLowerCase();
      if (!UUID.test(id)) throw new FormError('Enter the other pattern id as a UUID.');
      const payload = { kind: kind.value, target: id };
      if (drop.checked && kind.value === 'duplicate') payload.remove_duplicate = true;
      const res = await adsieve.post(`/admin/patterns/${p.community_id}/link`, payload);
      update(res.pattern);
      toast('Pattern linked.');
    },
  });
}

