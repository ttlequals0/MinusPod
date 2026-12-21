import { getSettings, logout, putSettings, testSettings } from '../api.js';
import { THEMES, THEME_GROUPS } from '../themes-catalog.js';
import { getMode, getThemeId, setThemeId } from '../theme.js';
import {
  badge, brandTitle, button, callout, card, clear, collapsible, confirmDialog, errorLine, errorPanel, field, h, icon, input, loader, pageHead, toast, whileBusy,
} from '../ui.js';

const SERVICES = [
  ['culvert', 'Culvert', 'https://relay.example.com', 'CULVERT_URL', 'CULVERT_ADMIN_TOKEN'],
  ['adsieve', 'AdSieve', 'https://adsieve.example.com', 'ADSIEVE_URL', 'ADSIEVE_ADMIN_TOKEN'],
];

export function mountSettings(root) {
  const services = h('div', { class: 'stack' });
  root.append(pageHead('Settings'), h('div', { class: 'stack' }, services, appearanceCard(), sessionCard()));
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
  const saveChange = async (change) => { const res = await putSettings(id, change); cleared = res.tokenCleared === true; };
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
  const formError = errorLine();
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
    success: 'Token cleared.',
    run: async () => { await putSettings(id, { token: null }); reload(); },
  }) }) : null;

  const tokenState = state.tokenFromEnv
    ? h('p', { class: 'hint', text: `Token set by the environment (${tokenVar}). Change it in the deployment.` })
    : h('div', { class: 'stack' }, h('p', { class: 'row-line' }, badge(state.tokenSet ? 'Token saved' : 'No token', state.tokenSet ? 'success' : 'warning')),
      tokenBox, h('div', { class: 'button-row' }, replace, clearToken));

  syncForm();

  return h('form', { class: 'card', novalidate: true, onsubmit: async (e) => {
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
        run: () => saveChange(change),
      });
      if (ok) done();
      return;
    }
    try {
      await whileBusy(save, () => saveChange(change));
      done();
    } catch (err) {
      formError.textContent = saveFailure(err);
      formError.hidden = false;
    }
  } },
  brandTitle(name, 'h2', { class: 'card-title' }),
  field(`${id}-url`, 'Base URL', url, state.urlFromEnv ? `Set by the environment (${urlVar}). Change it in the deployment.` : 'The address of the server, without a path.'),
  addressWarning,
  tokenState,
  formError,
  h('div', { class: 'button-row' }, state.urlFromEnv && state.tokenFromEnv ? null : save, test),
  results);
}

function testRow(label, result, text) {
  return h('p', { class: 'row-line test-row' }, badge(result.ok ? 'OK' : 'Failed', result.ok ? 'success' : 'danger'), h('span', { text: `${label}: ${text || 'no detail'}` }));
}

// The app's Appearance picker: themes by group, a three-colour swatch each, a check on the selected one.
function appearanceCard() {
  const groups = h('div', { class: 'theme-groups' });
  const render = () => {
    const mode = getMode();
    const selected = getThemeId();
    groups.replaceChildren(...THEME_GROUPS.map((group) => {
      const themes = THEMES.filter((t) => t.group === group);
      if (!themes.length) return null;
      return h('div', {}, h('p', { class: 'theme-group', text: group }),
        h('div', { class: 'theme-grid' }, themes.map((t) => {
          const only = !t.light && t.dark ? 'dark' : !t.dark && t.light ? 'light' : null;
          const active = t.id === selected;
          const [background, card, primary] = t.swatch[mode];
          return h('button', { type: 'button', class: `theme-option${active ? ' active' : ''}`, 'aria-pressed': String(active), onclick: () => setThemeId(t.id) },
            h('span', { class: 'swatch', 'aria-hidden': 'true', 'data-testid': `theme-swatch-${t.id}` },
              ...[background, card, primary].map((c) => h('span', { 'data-color': c }))),
            h('span', { class: 'theme-name' }, t.label,
              only ? h('span', { class: 'muted small theme-only', text: `(${only} only)`, title: `${only === 'dark' ? 'Light' : 'Dark'} mode uses the default ${only === 'dark' ? 'light' : 'dark'} theme` }) : null),
            active ? icon('check', 'theme-check') : null);
        })));
    }));
    groups.querySelectorAll('.swatch span').forEach((span) => { span.style.backgroundColor = span.dataset.color; });
  };
  render();
  const onChange = () => (groups.isConnected ? render() : document.removeEventListener('themechange', onChange));
  document.addEventListener('themechange', onChange);
  return collapsible({ title: 'Appearance', subtitle: 'Color theme for the interface', key: 'settings-section-appearance' }, groups);
}

function sessionCard() {
  return card('Session',
    callout('The dashboard holds your admin tokens. Sign out on a shared device.'),
    button('Sign out', { variant: 'secondary', onclick: async () => {
      try { await logout(); location.reload(); } catch { toast('Could not sign out.', 'error'); }
    } }));
}
