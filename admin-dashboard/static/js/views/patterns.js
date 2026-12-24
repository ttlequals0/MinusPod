import { adsieve, query } from '../api.js';
import { currentState, navigate } from '../router.js';
import {
  append, badge, button, callout, checkbox, clear, clearFieldError, confirmDialog, dateTime, duration, errorLine, facts, field, FormError,
  h, hashChip, HEX64, input, modal, num, pagedTable, select, sentence, setFieldError, UUID,
} from '../ui.js';

const STATUSES = ['active', 'hidden', 'removed', 'archived'];
const MATCHES = ['exact', 'alias', 'fuzzy', 'unknown'];
const MATCH_LABELS = { exact: 'Exact', alias: 'Alias', fuzzy: 'Fuzzy', unknown: 'Unknown' };
const CATEGORIES = ['sponsor', 'cross_promo', 'self_promo', 'interaction', 'intro', 'outro', 'recap'];
const REMOVE_REASONS = [['takedown', 'Takedown'], ['duplicate', 'Duplicate'], ['abuse', 'Abuse'], ['other', 'Other']];
const STATUS_TONE = { active: 'success', hidden: 'warning', removed: 'danger', archived: 'muted' };
const PAGE = 50;

const option = (list, any) => [['', any], ...list.map((v) => [v, sentence(v)])];
const excerpt = (text) => (text.length > 140 ? `${text.slice(0, 140)}...` : text);

export function mountPatterns(body, state) {
  const status = select(option(STATUSES, 'Any status'), '', { id: 'f-status' });
  const match = select(option(MATCHES, 'Any match'), '', { id: 'f-match' });
  const submitter = input({ placeholder: '64 hexadecimal characters' });
  const downvoted = input({ type: 'number', inputmode: 'numeric', min: 1, max: 90, placeholder: '1 to 90' });
  const list = h('div', { class: 'stack' });
  const initial = state?.submitter || currentState()?.submitter;
  if (initial) submitter.value = initial;

  const submitterError = errorLine();
  const submitterField = field('f-submitter', 'Submitter', submitter);
  submitterField.append(submitterError);
  const readFilters = () => ({
    status: status.value, sponsor_match: match.value, submitter: submitter.value.trim().toLowerCase(), downvoted_within_days: downvoted.value.trim(),
  });
  let filters = readFilters();
  let table;

  const apply = () => {
    clearFieldError(submitter, submitterError);
    const next = readFilters();
    if (next.submitter && !HEX64.test(next.submitter)) {
      setFieldError(submitter, submitterError, 'Enter a submitter ID of 64 hexadecimal characters.');
      submitter.focus();
      return;
    }
    filters = next;
    table.reload();
  };
  const reset = () => { status.value = ''; match.value = ''; submitter.value = ''; downvoted.value = ''; apply(); };

  const filterForm = h('form', { class: 'filters', onsubmit: (e) => { e.preventDefault(); apply(); } },
    field('f-status', 'Status', status), field('f-match', 'Sponsor match', match),
    submitterField, field('f-down', 'Downvoted in the last (days)', downvoted),
    h('div', { class: 'button-row' }, button('Apply filters', { variant: 'primary', type: 'submit' }), button('Clear filters', { onclick: reset })));
  const details = h('details', { class: 'filter-box' }, h('summary', { class: 'btn btn-secondary', text: 'Filters' }), filterForm);
  const wide = matchMedia('(min-width: 768px)');
  const syncOpen = () => { details.open = wide.matches; };
  syncOpen();
  wide.addEventListener('change', syncOpen);

  table = pagedTable(list, {
    noun: 'patterns', caption: 'Patterns', key: (p) => p.community_id,
    emptyText: () => (Object.values(filters).some(Boolean) ? 'No patterns match these filters.' : 'No patterns yet.'),
    fetchPage: async (after) => {
      const res = await adsieve.get(`/admin/patterns${query({ ...filters, limit: PAGE, after })}`);
      return { items: res.patterns, next: res.next_after };
    },
    columns: [
      { label: 'Sponsor', primary: true, cell: (p) => p.sponsor || 'No sponsor' },
      { label: 'Status', cell: (p) => badge(sentence(p.status), STATUS_TONE[p.status]) },
      { label: 'Category', cell: (p) => badge(sentence(p.category || 'sponsor'), 'blue') },
      { label: 'Text', stacked: true, cell: (p) => h('span', { class: 'clamp', text: excerpt(p.text_template) }) },
      { label: 'Votes', num: true, cell: (p) => `${num(p.upvotes)} up, ${num(p.downvotes)} down` },
      { label: 'Created', cell: (p) => dateTime(p.created_at) },
      { actions: true, cell: (p) => button('Open', { 'aria-label': `Open pattern ${p.sponsor || 'without sponsor'}`, onclick: () => openPattern(p) }) },
    ],
  });

  function openPattern(pattern) {
    const view = h('div', { class: 'stack' });
    const close = button('Close', { variant: 'secondary' });
    const dialog = modal({ title: pattern.sponsor ? `Pattern: ${pattern.sponsor}` : 'Pattern', body: view, footer: close, wide: true });
    close.addEventListener('click', () => dialog.close());
    const update = (p) => { table.update(p); fill(p); };
    const fill = (p) => append(clear(view), patternDetail(p, update, dialog));
    fill(pattern);
  }

  body.append(details, list);
  return () => wide.removeEventListener('change', syncOpen);
}

function patternDetail(p, update, dialog) {
  const target = hashChip(p.community_id, 'pattern ID');
  const act = (config, call, success) => confirmDialog({ ...config, target, success, run: async () => { update((await call()).pattern); } });
  const base = `/admin/patterns/${p.community_id}`;
  const actions = [];
  if (p.status === 'removed') {
    actions.push(button('Restore', { variant: 'primary', onclick: () => act({
      title: 'Restore this pattern?', lead: 'It is published again, its counted strikes are cleared and it is locked.', confirmLabel: 'Restore pattern', busyLabel: 'Restoring...',
    }, () => adsieve.post(`${base}/restore`), 'Pattern restored.') }));
  } else {
    actions.push(button('Remove', { variant: 'destructive-outline', onclick: () => removeDialog(p, target, update) }));
  }
  actions.push(button(p.locked ? 'Unlock' : 'Lock', { onclick: () => act(p.locked
    ? { title: 'Unlock this pattern?', lead: 'Downvotes can count as strikes against it again.', confirmLabel: 'Unlock pattern', busyLabel: 'Unlocking...' }
    : { title: 'Lock this pattern?', lead: 'It becomes immune to strikes until you unlock it.', confirmLabel: 'Lock pattern', busyLabel: 'Locking...' },
  () => (p.locked ? adsieve.del(`${base}/lock`) : adsieve.post(`${base}/lock`)), p.locked ? 'Pattern unlocked.' : 'Pattern locked.') }));
  actions.push(button('Correct', { onclick: () => correctDialog(p, target, update) }));
  actions.push(button('Link', { onclick: () => linkDialog(p, target, update) }));
  if (p.submitter) {
    actions.push(button('Submitter', { onclick: () => { dialog.close(); navigate('/adsieve/submitters', { submitter: p.submitter }); } }));
  }
  const takedown = p.removal_reason === 'takedown';
  return [
    h('div', { class: 'badge-row' },
      badge(sentence(p.status), STATUS_TONE[p.status]), p.locked ? badge('Locked', 'primary') : null,
      badge(`${sentence(p.tier)} tier`, 'muted'), badge(`Match: ${MATCH_LABELS[p.sponsor_match] || p.sponsor_match}`, 'muted')),
    takedown ? callout('This pattern was removed by takedown. Its text is deleted and it cannot be restored.', 'warning') : null,
    h('div', { class: 'action-grid' }, actions),
    facts([
      ['Pattern ID', hashChip(p.community_id, 'pattern ID')],
      ['Sponsor', p.sponsor], ['Aliases', p.sponsor_aliases.length ? p.sponsor_aliases.join(', ') : '-'],
      ['Category', sentence(p.category || 'sponsor')], ['Language', p.source_language],
      ['Votes', `${num(p.upvotes)} up, ${num(p.downvotes)} down, ${num(p.counted_strikes)} counted strikes`],
      ['Average length', duration(p.avg_duration)],
      ['Removal reason', p.removal_reason ? sentence(p.removal_reason) : '-'],
      ['Created', dateTime(p.created_at)], ['Last confirmed', dateTime(p.last_confirmed_at)],
      ['Submitter', hashChip(p.submitter, 'submitter id')],
      ['Show', p.show_hash ? hashChip(p.show_hash, 'show hash') : '-'],
      ['Network', p.network_id], ['Ad platform', p.ad_platform_id],
      ['Variant of', p.variant_of ? hashChip(p.variant_of, 'pattern ID') : '-'],
      ['Text hash', hashChip(p.canonical_hash, 'text hash')],
    ]),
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
    title: 'Remove this pattern?', lead: 'The pattern stops syncing to clients.', target, confirmLabel: 'Remove pattern', busyLabel: 'Removing...', tone: 'danger', success: 'Pattern removed.',
    body: h('div', { class: 'stack' }, field('rm-reason', 'Reason', reason), lead, field('rm-note', 'Note (optional)', note, 'Up to 500 characters.')),
    run: async () => {
      const res = await adsieve.post(`/admin/patterns/${p.community_id}/remove`, { reason: reason.value, note: note.value.trim() || undefined });
      update(res.pattern);
    },
  });
}

function correctDialog(p, target, update) {
  const sponsor = input({ maxlength: 60, value: p.sponsor || '' });
  const category = select(CATEGORIES.map((c) => [c, sentence(c)]), p.category || 'sponsor');
  return confirmDialog({
    title: 'Correct this pattern?', lead: 'Changes the sponsor name or category in place. Syncing clients receive the correction.', target, confirmLabel: 'Save correction', busyLabel: 'Saving...', success: 'Correction saved.',
    body: h('div', { class: 'stack' },
      field('co-sponsor', 'Sponsor', sponsor, 'Leave empty to clear the sponsor.'), field('co-category', 'Category', category)),
    run: async () => {
      const payload = {};
      if (sponsor.value.trim() !== (p.sponsor || '')) payload.sponsor = sponsor.value.trim() || null;
      if (category.value !== (p.category || 'sponsor')) payload.category = category.value;
      if (!Object.keys(payload).length) throw new FormError('Change the sponsor or the category first.');
      const res = await adsieve.post(`/admin/patterns/${p.community_id}/correct`, payload);
      update(res.pattern);
    },
  });
}

function linkDialog(p, target, update) {
  const kind = select([['duplicate', 'Duplicate of'], ['variant', 'Variant of']], 'duplicate');
  const to = input({ placeholder: 'Pattern ID of the other pattern' });
  const { box: drop, row: dropRow } = checkbox('ln-remove', 'Remove this pattern after linking (duplicates only)');
  return confirmDialog({
    title: 'Link this pattern?', lead: 'Marks this pattern as a duplicate or variant of another pattern with the same sponsor and language.', target, confirmLabel: 'Link pattern', busyLabel: 'Linking...', success: 'Pattern linked.',
    body: h('div', { class: 'stack' },
      field('ln-kind', 'Relationship', kind), field('ln-target', 'Other pattern', to),
      dropRow),
    run: async () => {
      const id = to.value.trim().toLowerCase();
      if (!UUID.test(id)) throw new FormError('Enter the other pattern ID as a UUID.');
      const payload = { kind: kind.value, target: id };
      if (drop.checked && kind.value === 'duplicate') payload.remove_duplicate = true;
      const res = await adsieve.post(`/admin/patterns/${p.community_id}/link`, payload);
      update(res.pattern);
    },
  });
}

