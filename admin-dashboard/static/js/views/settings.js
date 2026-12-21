import { getSettings, logout, putSettings, testSettings } from '../api.js';
import { THEMES, THEME_GROUPS } from '../themes-catalog.js';
import { getModeChoice, getThemeId, setModeChoice, setThemeId } from '../theme.js';
import {
  badge, button, callout, card, clear, confirmDialog, errorPanel, field, h, input, loader, pageHead, select, toast, whileBusy,
} from '../ui.js';

const SERVICES = [
  ['culvert', 'Culvert', 'https://relay.example.com', 'CULVERT_URL', 'CULVERT_ADMIN_TOKEN'],
  ['adsieve', 'AdSieve', 'https://adsieve.example.com', 'ADSIEVE_URL', 'ADSIEVE_ADMIN_TOKEN'],
];

export function mountSettings(root) {
  const services = h('div', { class: 'stack' });
  root.append(pageHead('Settings'), services, appearanceCard(), sessionCard());
  loader(services, 'settings', getSettings, (data, reload) => {
    services.append(...SERVICES.map((s) => serviceCard(s, data.services[s[0]], reload)));
  }, { rows: 4 });
}

function serviceCard([id, name, placeholder, urlVar, tokenVar], state, reload) {
  const url = input({ type: 'text', inputmode: 'url', value: state.url || '', placeholder, readOnly: state.urlFromEnv });
  const token = input({ type: 'password', autocomplete: 'new-password', placeholder: 'Paste the admin token' });
  const tokenBox = h('div', { hidden: true }, field(`${id}-token`, 'New token', token));
  const results = h('div', { class: 'stack', 'aria-live': 'polite' });
  let cleared = false;
  const save1 = async (change) => { const res = await putSettings(id, change); cleared = res.tokenCleared === true; };
  const done = () => {
    toast(cleared ? `${name} settings saved. The saved token was cleared. Enter it again.` : `${name} settings saved.`, cleared ? 'error' : 'success');
    reload();
  };
  const saveFailure = (err) => {
    if (err.code === 'invalid_url') return 'Could not save the address. Enter a full http or https address.';
    if (err.code === 'invalid_token') return 'Could not save the token. Save an address first, then check the token.';
    if (err.code === 'set_by_environment') return `Could not save ${name} settings. They are set by the environment.`;
    return err.message || `Could not save ${name} settings.`;
  };
  const save = button('Save', { variant: 'primary', type: 'submit' });
  const test = button('Test connection', { onclick: () => runTest() });
  const addressWarning = callout('Changing the address clears the saved token. Enter the token again.', 'warning');
  addressWarning.hidden = true;
  const formError = h('p', { class: 'form-error', role: 'alert', hidden: true });
  const replace = button(state.tokenSet ? 'Replace token' : 'Add token', { onclick: () => showToken() });

  const origin = (value) => { try { return new URL(value).origin; } catch { return null; } };
  const originChanged = () => state.tokenSet && !state.urlFromEnv && origin(url.value.trim()) !== origin(state.url || '');
  function showToken() {
    tokenBox.hidden = false;
    replace.hidden = true;
    token.focus();
  }
  function syncForm() {
    const hasUrl = url.value.trim() !== '';
    token.disabled = !hasUrl;
    replace.disabled = !hasUrl;
    token.placeholder = hasUrl ? 'Paste the admin token' : 'Save an address first';
    const warn = originChanged();
    addressWarning.hidden = !warn;
    if (warn && tokenBox.hidden) showToken();
  }
  url.addEventListener('input', syncForm);

  async function runTest() {
    clear(results);
    try {
      const r = await whileBusy(test, () => testSettings(id));
      results.append(testRow('Public check', r.public, r.public.ok ? `HTTP ${r.public.status}${r.public.version ? `, version ${r.public.version}` : ''}` : r.public.error),
        testRow('Admin check', r.admin, r.admin.ok ? `HTTP ${r.admin.status}` : r.admin.error));
    } catch (err) {
      results.append(errorPanel(err, 'the connection test', runTest));
    }
  }

  const clearToken = state.tokenSet && !state.tokenFromEnv ? button('Clear token', { variant: 'destructive-outline', onclick: () => confirmDialog({
    title: 'Clear the saved token?', lead: `The dashboard stops sending admin requests to ${name} until you add a new token.`,
    target: `${name} admin token`, confirmLabel: 'Clear token', tone: 'danger',
    run: async () => { await putSettings(id, { token: null }); toast('Token cleared.'); reload(); },
  }) }) : null;

  const tokenState = state.tokenFromEnv
    ? h('p', { class: 'muted', text: `Token set by the environment (${tokenVar}). Change it in the deployment.` })
    : h('div', { class: 'stack' }, h('p', { class: 'row-line' }, badge(state.tokenSet ? 'Token saved' : 'No token', state.tokenSet ? 'success' : 'warning')),
      tokenBox, h('div', { class: 'button-row' }, replace, clearToken));

  syncForm();

  return h('form', { class: 'card stack', novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    const change = {};
    formError.hidden = true;
    if (!state.urlFromEnv && url.value.trim() !== (state.url || '')) change.url = url.value.trim() || null;
    if (!tokenBox.hidden && token.value) change.token = token.value;
    if (!Object.keys(change).length) { toast('Nothing to save yet.', 'error'); return; }
    if (change.url && originChanged() && !change.token) {
      const ok = await confirmDialog({
        title: 'Change the address?', lead: 'Changing the address clears the saved token. Enter the token again.',
        target: `${name} address`, confirmLabel: 'Save and clear token', tone: 'danger',
        run: () => save1(change),
      });
      if (ok) done(change);
      return;
    }
    try {
      await whileBusy(save, () => save1(change));
      done(change);
    } catch (err) {
      formError.textContent = saveFailure(err);
      formError.hidden = false;
    }
  } },
  h('h2', { class: 'card-title', text: name }),
  field(`${id}-url`, 'Base URL', url, state.urlFromEnv ? `Set by the environment (${urlVar}). Change it in the deployment.` : 'The address of the server, without a path.'),
  addressWarning,
  tokenState,
  formError,
  h('div', { class: 'button-row' }, save, test),
  results);
}

function testRow(label, result, text) {
  return h('p', { class: 'row-line test-row' }, badge(result.ok ? 'OK' : 'Failed', result.ok ? 'success' : 'danger'), h('span', { text: `${label}: ${text || 'no detail'}` }));
}

function appearanceCard() {
  const currentId = getThemeId();
  const themeSelect = h('select', { class: 'select', id: 'theme-id', onchange: () => setThemeId(themeSelect.value) },
    THEME_GROUPS.map((group) => {
      const themes = THEMES.filter((t) => t.group === group);
      return themes.length ? h('optgroup', { label: group }, themes.map((t) => {
        const note = t.light === t.dark ? '' : t.dark ? ' (dark only)' : ' (light only)';
        return h('option', { value: t.id, text: `${t.label}${note}`, selected: t.id === currentId });
      })) : null;
    }));
  const mode = select([['system', 'System'], ['light', 'Light'], ['dark', 'Dark']], getModeChoice(), { id: 'theme-mode', onchange: () => setModeChoice(mode.value) });
  return card('Appearance',
    h('div', { class: 'form-grid' }, field('theme-id', 'Theme', themeSelect), field('theme-mode', 'Mode', mode)),
    h('p', { class: 'muted small', text: 'A theme with one mode uses the Slate palette for the other mode. This choice is saved in this browser.' }));
}

function sessionCard() {
  return card('Session',
    callout('The dashboard holds your admin tokens. Sign out on a shared device.'),
    button('Sign out', { variant: 'secondary', onclick: async () => {
      try { await logout(); location.reload(); } catch { toast('Could not sign out.', 'error'); }
    } }));
}
