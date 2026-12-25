import { getHealth, getSettings, logout, putSettings, testSettings } from '../api.js';
import { setNavigationGuard } from '../router.js';
import { THEMES, THEME_GROUPS } from '../themes-catalog.js';
import { getMode, getThemeId, setThemeId } from '../theme.js';
import {
  badge, brandTitle, button, callout, card, clearFieldError, collapsible, confirmDialog, errorLine, errorPanel, field, h, icon, input, loader, pageHead, setFieldError, toast, whileBusy,
} from '../ui.js';

const SERVICES = [
  ['culvert', 'Culvert', 'https://relay.example.com', 'CULVERT_URL', 'CULVERT_ADMIN_TOKEN'],
  ['adsieve', 'AdSieve', 'https://adsieve.example.com', 'ADSIEVE_URL', 'ADSIEVE_ADMIN_TOKEN'],
];

const PROBE_ERRORS = {
  not_configured: 'Not configured',
  no_token: 'No admin token saved',
  upstream_unreachable: 'Could not reach the server',
  upstream_timeout: 'Timed out waiting for the server',
  response_too_large: 'Response was too large',
  bad_upstream_response: 'Server returned an invalid response',
};

function describeProbeError(code) {
  if (!code) return 'No detail';
  if (PROBE_ERRORS[code]) return PROBE_ERRORS[code];
  const match = /^http_(\d+)$/.exec(code);
  return match ? `Server returned HTTP ${match[1]}` : 'Unexpected error';
}

export function mountSettings(root) {
  const services = h('div', { class: 'stack' });
  const dirtyChecks = new Map();
  const hasDirty = () => [...dirtyChecks.values()].some((fn) => fn());
  const onBeforeUnload = (e) => {
    if (hasDirty()) {
      e.preventDefault();
      e.returnValue = '';
    }
  };
  addEventListener('beforeunload', onBeforeUnload);
  setNavigationGuard(hasDirty, () => confirmDialog({
    title: 'Discard unsaved changes?',
    lead: 'You have unsaved edits in Settings. Leaving this page will discard them.',
    confirmLabel: 'Discard changes',
    tone: 'danger',
    run: () => {},
  }));
  root.append(pageHead('Settings'), h('div', { class: 'stack' }, services, appearanceCard(), sessionCard(), aboutLine()));
  const run = loader(services, 'settings', getSettings, (data, reload) => {
    dirtyChecks.clear();
    const build = (service, fresh) => {
      const el = serviceCard(service, fresh.services[service[0]], () => refreshOne(service, el), (fn) => dirtyChecks.set(service[0], fn));
      return el;
    };
    // Re-render only the saved card so edits in the other card survive; a failed re-fetch falls back to the full loader and its retry panel.
    const refreshOne = async (service, el) => {
      try {
        const fresh = await getSettings();
        if (el.isConnected) el.replaceWith(build(service, fresh));
      } catch {
        if (el.isConnected) reload();
      }
    };
    services.append(...SERVICES.map((s) => build(s, data)));
  }, { rows: 4 });
  return () => {
    removeEventListener('beforeunload', onBeforeUnload);
    setNavigationGuard(null);
    run.abort();
  };
}

function serviceCard([id, name, placeholder, urlVar, tokenVar], state, reload, registerDirty) {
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
  const clearErrors = () => { clearFieldError(url, formError); clearFieldError(token, formError); };
  function showToken(focus = true) {
    clearErrors();
    tokenBox.hidden = false;
    replace.hidden = true;
    if (focus) token.focus();
  }
  function syncForm() {
    const hasUrl = url.value.trim() !== '';
    token.disabled = !hasUrl;
    replace.disabled = !hasUrl;
    token.placeholder = hasUrl ? 'Paste the admin token' : 'Save an address first';
    const warn = originChanged();
    addressWarning.hidden = !warn;
    if (warn && tokenBox.hidden) showToken(false);
  }
  url.addEventListener('input', () => { clearErrors(); syncForm(); });
  token.addEventListener('input', clearErrors);
  registerDirty(() => (!state.urlFromEnv && url.value.trim() !== (state.url || '')) || (!tokenBox.hidden && token.value !== ''));

  const clearToken = state.tokenSet && !state.tokenFromEnv ? button('Clear token', { variant: 'destructive-outline', onclick: () => confirmDialog({
    title: 'Clear the saved token?', lead: `The dashboard stops sending admin requests to ${name} until you add a new token.`,
    target: `${name} admin token`, confirmLabel: 'Clear token', busyLabel: 'Clearing...', tone: 'danger',
    success: 'Token cleared.',
    run: async () => { await putSettings(id, { token: null }); reload(); },
  }) }) : null;

  const busyControls = () => [url, token, replace, clearToken, test, state.urlFromEnv && state.tokenFromEnv ? null : save].filter(Boolean);

  async function runTest() {
    results.replaceChildren(h('p', { class: 'muted small', role: 'status', text: 'Testing connection...' }));
    try {
      const r = await whileBusy(busyControls(), () => testSettings(id));
      results.replaceChildren(
        testRow('Public check', r.public, r.public.ok ? `HTTP ${r.public.status}${r.public.version ? `, version ${r.public.version}` : ''}` : describeProbeError(r.public.error)),
        testRow('Admin check', r.admin, r.admin.ok ? `HTTP ${r.admin.status}` : describeProbeError(r.admin.error)));
    } catch (err) {
      results.replaceChildren(errorPanel(err, 'the connection test', runTest));
    } finally {
      syncForm();
    }
  }

  const tokenState = state.tokenFromEnv
    ? h('p', { class: 'hint', text: `Token set by the environment (${tokenVar}). Change it in the deployment.` })
    : h('div', { class: 'stack' }, h('p', { class: 'row-line' }, badge(state.tokenSet ? 'Token saved' : 'No token', state.tokenSet ? 'success' : 'warning')),
      tokenBox, h('div', { class: 'button-row' }, replace, clearToken));

  syncForm();

  return h('form', { class: 'card', novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    const change = {};
    clearErrors();
    if (!state.urlFromEnv && url.value.trim() !== (state.url || '')) change.url = url.value.trim() || null;
    if (!tokenBox.hidden && token.value) change.token = token.value;
    if (!Object.keys(change).length) {
      const target = !tokenBox.hidden && !token.value ? token : (!state.urlFromEnv ? url : token);
      setFieldError(target, formError, 'Nothing to save yet.');
      target.focus();
      return;
    }
    if (change.url && originChanged() && !change.token) {
      const ok = await confirmDialog({
        title: 'Change the address?', lead: 'Changing the address clears the saved token. Enter the token again.',
        target: `${name} address`, confirmLabel: 'Save and clear token', busyLabel: 'Saving...', tone: 'danger',
        run: () => saveChange(change),
      });
      if (ok) done();
      return;
    }
    try {
      await whileBusy(busyControls(), () => saveChange(change));
      done();
    } catch (err) {
      const msg = saveFailure(err);
      if (err.code === 'invalid_url') {
        setFieldError(url, formError, msg);
        url.focus();
      } else if (err.code === 'invalid_token') {
        const target = tokenBox.hidden ? url : token;
        setFieldError(target, formError, msg);
        target.focus();
      } else {
        formError.textContent = msg;
        formError.hidden = false;
      }
    } finally {
      syncForm();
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

function aboutLine() {
  const value = h('span', { text: '-' });
  const line = h('div', { class: 'row-line about-line muted small' },
    h('span', { class: 'link-tap' }, 'Dashboard version: ', value),
    h('a', { class: 'link-tap', href: 'https://minuspod.app/docs/admin-dashboard/', target: '_blank', rel: 'noopener noreferrer', text: 'Documentation' }));
  getHealth().then((data) => {
    if (typeof data?.version !== 'string' || !data.version) return;
    value.replaceWith(h('a', { class: 'link-tap', href: 'https://github.com/ttlequals0/MinusPod/tree/main/admin-dashboard', target: '_blank', rel: 'noopener noreferrer', 'aria-label': `Dashboard version ${data.version} on GitHub`, text: data.version }));
  }).catch(() => {});
  return line;
}
