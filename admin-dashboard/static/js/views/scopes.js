import { adsieve } from '../api.js';
import { badge, button, callout, confirmDialog, emptyState, field, FormError, h, input, loader, num, select, words } from '../ui.js';

const ID = /^[a-z0-9_]{1,40}$/;
const KINDS = [['network', 'Network'], ['ad_platform', 'Ad platform']];

export function mountScopes(body) {
  const holder = h('div', { class: 'stack' });
  body.append(holder);
  const reload = loader(holder, 'ad scopes', () => adsieve.get('/admin/ad-scopes'), (d) => {
    const act = (action, scope, kind, config) => confirmDialog({
      ...config, target: `${scope.name} (${scope.id})`,
      run: async () => { await adsieve.post('/admin/ad-scopes', { action, kind, id: scope.id }); reload(); },
    });
    const scopeCard = (scope, kind, buttons) => h('li', { class: 'scope' },
      h('div', { class: 'row-line' }, h('strong', { text: scope.name }), scope.retired ? badge('Retired', 'warning') : null),
      h('p', { class: 'muted small', text: `${scope.id}${scope.added_in ? `, added in version ${scope.added_in}` : ''}${scope.active_show_count !== undefined ? `, ${num(scope.active_show_count)} active shows` : ''}` }),
      h('p', { class: 'chips' }, scope.signatures.map((s) => h('code', { class: 'chip', text: s }))),
      buttons);
    const published = (title, list, kind) => h('section', { class: 'card' },
      h('h2', { class: 'card-title', text: `${title} (${list.length})` }),
      list.length ? h('ul', { class: 'plain scope-list' }, list.map((s) => scopeCard(s, kind, s.retired ? null
        : button('Retire', { variant: 'destructive-outline', onclick: () => act('retire', s, kind, {
          title: `Retire ${s.name}?`, lead: 'The entry stops applying to new patterns. Its ID stays reserved.', confirmLabel: 'Retire entry', busyLabel: 'Retiring...', tone: 'danger', success: 'Entry retired.',
        }) })))) : emptyState(`No ${title.toLowerCase()} yet.`));
    holder.append(
      h('p', { class: 'muted small', text: `Ad scopes version ${d.ad_scopes_version}.` }),
      h('section', { class: 'card' },
        h('h2', { class: 'card-title', text: `Candidates (${d.candidates.length})` }),
        d.candidates.length ? h('ul', { class: 'plain scope-list' }, d.candidates.map((c) => scopeCard(c, c.kind,
          button('Approve', { variant: 'primary', onclick: () => act('approve', c, c.kind, {
            title: `Approve ${c.name}?`, lead: `Publishes this ${words(c.kind)} to the ad scope lists. Its ID is permanent.`, confirmLabel: 'Approve candidate', busyLabel: 'Approving...', success: 'Candidate approved.',
          }) })))) : emptyState('No candidates yet.')),
      published('Networks', d.networks, 'network'), published('Ad platforms', d.ad_platforms, 'ad_platform'),
      addForm(() => reload()));
  }, { rows: 5 });
}

function addForm(done) {
  const kind = select(KINDS, 'network');
  const id = input({ maxlength: 40, placeholder: 'example_network' });
  const name = input({ maxlength: 80, placeholder: 'Example network' });
  const sigs = h('textarea', { class: 'textarea', rows: 4, spellcheck: 'false', autocapitalize: 'off' });
  const count = input({ type: 'number', inputmode: 'numeric', min: 0, placeholder: '0' });
  return h('form', { class: 'card stack', novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    const signatures = sigs.value.split('\n').map((s) => s.trim()).filter(Boolean);
    confirmDialog({
      title: `Add ${kind.value === 'network' ? 'network' : 'ad platform'}?`, lead: 'Publishes a new entry. Its ID is permanent and cannot be reused.',
      target: name.value.trim() || 'New entry', confirmLabel: 'Add entry', busyLabel: 'Adding...', success: 'Entry added.',
      run: async () => {
        if (!ID.test(id.value.trim())) throw new FormError('The ID uses lowercase letters, digits and underscores, up to 40 characters.');
        if (!name.value.trim()) throw new FormError('Enter a name.');
        if (!signatures.length || signatures.length > 20 || signatures.some((s) => s.length > 100)) throw new FormError('Enter 1 to 20 signatures of up to 100 characters, one per line.');
        const payload = { action: 'add', kind: kind.value, id: id.value.trim(), name: name.value.trim(), signatures };
        if (count.value.trim()) payload.active_show_count = Number(count.value);
        await adsieve.post('/admin/ad-scopes', payload);
        done();
      },
    });
  } },
  h('h2', { class: 'card-title', text: 'Add an entry' }),
  callout('An ID cannot change or be reused once it is added.'),
  field('sc-kind', 'Type', kind), field('sc-id', 'ID', id), field('sc-name', 'Name', name),
  field('sc-sigs', 'Signatures', sigs, 'One per line, up to 20.'), field('sc-count', 'Active shows (optional)', count),
  button('Add entry', { variant: 'primary', type: 'submit' }));
}

