import { session, setHostRefusedHandler, setUnauthenticatedHandler } from './api.js';
import { applyTheme, getMode, toggleMode } from './theme.js';
import { onRouteChange, start } from './router.js';
import { clear, h, icon, errorPanel, logo } from './ui.js';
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
let lastSection = null;
let lastPath = null;

applyTheme();

const navLink = (className) => ([path, label, iconName]) => h('a', { class: className, href: `#${path}`, 'data-path': path },
  icon(iconName, className === 'tab-link' ? 'tab-icon' : ''), h('span', { text: label }));

function themeButton() {
  const button = h('button', { class: 'header-btn', type: 'button', 'aria-label': 'Toggle theme', onclick: toggleMode });
  const sync = () => button.replaceChildren(icon(getMode() === 'dark' ? 'sun' : 'moon'));
  sync();
  document.addEventListener('themechange', () => { if (button.isConnected) sync(); });
  return button;
}

function buildShell() {
  const main = h('main', { id: 'main', class: 'main gutter' });
  app.replaceChildren(
    h('a', { class: 'skip', href: '#main', text: 'Skip to content', onclick: (e) => { e.preventDefault(); main.focus(); } }),
    h('header', { class: 'app-header' },
      h('div', { class: 'app-header-inner gutter' },
        h('a', { class: 'brand', href: '#/overview', 'aria-label': 'MinusPod admin overview' },
          logo(),
          h('span', { class: 'brand-note', text: 'Admin' })),
        h('nav', { class: 'top-nav', 'aria-label': 'Primary' }, NAV.map(navLink('nav-link'))),
        themeButton())),
    main,
    h('nav', { class: 'bottom-nav gutter', 'aria-label': 'Primary mobile' },
      h('ul', {}, NAV.map((item) => h('li', {}, navLink('tab-link')(item))))));
  main.tabIndex = -1;
  return { main };
}

function showRoute(path, state) {
  if (!shell) return;
  cleanup?.();
  cleanup = null;
  const base = `/${path.split('/')[1]}`;
  const match = NAV.find(([p]) => p === base) || NAV[0];
  const sectionChanged = match[0] !== lastSection;
  lastSection = match[0];
  const pageKey = `${path} ${JSON.stringify(state ?? null)}`;
  const pathChanged = pageKey !== lastPath;
  lastPath = pageKey;
  document.querySelectorAll('.nav-link, .tab-link').forEach((a) => {
    if (a.dataset.path === match[0]) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  const active = document.activeElement;
  const activeTabHref = !sectionChanged && active instanceof HTMLAnchorElement && active.closest('.tabs')
    ? active.getAttribute('href') : null;
  const wasInMain = !sectionChanged && shell.main.contains(active);
  clear(shell.main);
  const result = match[3](shell.main, { path, state });
  cleanup = typeof result === 'function' ? result : null;
  document.title = `${match[1]} - MinusPod admin`;
  if (sectionChanged) {
    scrollTo(0, 0);
    shell.main.querySelector('#page-title')?.focus({ preventScroll: true });
  } else if (activeTabHref) {
    shell.main.querySelector(`.tabs a.tab[href="${CSS.escape(activeTabHref)}"]`)?.focus({ preventScroll: true });
  } else if (pathChanged) {
    scrollTo(0, 0);
    shell.main.querySelector('#page-title')?.focus({ preventScroll: true });
  } else if (wasInMain && !shell.main.contains(document.activeElement)) {
    shell.main.focus({ preventScroll: true });
  }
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
  lastSection = null;
  lastPath = null;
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
    h('span', { class: 'brand brand-large' }, logo('MinusPod')),
    h('h1', { text: 'This address is not accepted', tabindex: -1 }),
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
