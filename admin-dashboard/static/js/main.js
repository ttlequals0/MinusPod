import { session, setHostRefusedHandler, setUnauthenticatedHandler } from './api.js';
import { applyTheme } from './theme.js';
import { onRouteChange, start } from './router.js';
import { clear, h, icon, errorPanel } from './ui.js';
import { mountLogin } from './views/login.js';
import { mountOverview } from './views/overview.js';
import { mountCulvert } from './views/culvert.js';
import { mountAdsieve } from './views/adsieve.js';
import { mountSettings } from './views/settings.js';

const NAV = [
  ['/overview', 'Overview', 'overview', mountOverview],
  ['/culvert', 'Culvert', 'culvert', mountCulvert],
  ['/adsieve', 'AdSieve', 'adsieve', mountAdsieve],
  ['/settings', 'Settings', 'settings', mountSettings],
];

const app = document.getElementById('app');
let cleanup = null;
let shell = null;
let routing = false;

applyTheme();

function navLinks(className) {
  return NAV.map(([path, label, iconName]) => h('a', { class: className, href: `#${path}`, 'data-path': path },
    icon(iconName), h('span', { text: label })));
}

function buildShell() {
  const main = h('main', { id: 'main', class: 'main' });
  const nav = (cls, label) => h('nav', { class: cls, 'aria-label': label }, navLinks('nav-link'));
  app.replaceChildren(
    h('a', { class: 'skip', href: '#main', text: 'Skip to content', onclick: (e) => { e.preventDefault(); main.focus(); } }),
    h('header', { class: 'app-header' },
      h('div', { class: 'app-header-inner' },
        h('span', { class: 'brand' }, h('span', { class: 'brand-mark', 'aria-hidden': 'true' }), 'MinusPod admin'),
        nav('top-nav', 'Primary'))),
    main,
    nav('bottom-nav', 'Primary mobile'));
  main.tabIndex = -1;
  return { main };
}

function showRoute(path, state) {
  if (!shell) return;
  cleanup?.();
  cleanup = null;
  const base = `/${path.split('/')[1]}`;
  const match = NAV.find(([p]) => p === base) || NAV[0];
  document.querySelectorAll('.nav-link').forEach((a) => {
    if (a.dataset.path === match[0]) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  clear(shell.main);
  const result = match[3](shell.main, { path, state });
  cleanup = typeof result === 'function' ? result : null;
  document.title = `${match[1]} - MinusPod admin`;
  scrollTo(0, 0);
  shell.main.querySelector('#page-title')?.focus({ preventScroll: true });
}

function enterApp() {
  shell = buildShell();
  if (!routing) {
    routing = true;
    onRouteChange((path, state) => showRoute(path, state));
  }
  start();
}

function teardown() {
  cleanup?.();
  cleanup = null;
  shell = null;
}

function leaveApp() {
  teardown();
  document.title = 'Sign in - MinusPod admin';
  mountLogin(app, enterApp);
}

setUnauthenticatedHandler(leaveApp);

function refuseHost() {
  teardown();
  document.title = 'Address not accepted - MinusPod admin';
  app.replaceChildren(h('main', { class: 'login' }, h('div', { class: 'card login-card' },
    h('h1', { class: 'login-title', text: 'This address is not accepted', tabindex: -1 }),
    h('p', { text: 'The dashboard was opened under an address it does not accept.' }),
    h('p', { class: 'muted', text: 'Ask the operator to add this address to DASHBOARD_ALLOWED_HOSTS, then reload the page.' }))));
}

setHostRefusedHandler(refuseHost);

async function boot() {
  clear(app);
  try {
    const { authenticated } = await session();
    if (authenticated) enterApp();
    else leaveApp();
  } catch (err) {
    if (err.status === 421) return;
    app.append(h('main', { class: 'main narrow' }, errorPanel(err, 'the dashboard', boot)));
  }
}

boot();
