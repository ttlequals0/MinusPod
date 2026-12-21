// Hash routes without identifiers. Ids travel in history.state, never in the URL.
const listeners = new Set();
let lastHref = '';
let lastState;

export const currentPath = () => location.hash.replace(/^#/, '') || '/overview';
export const currentState = () => history.state;

export function navigate(path, state = null) {
  history.pushState(state, '', `#${path}`);
  fire();
}

export function replaceState(state) {
  history.replaceState(state, '');
  lastState = state;
}

export const onRouteChange = (fn) => listeners.add(fn);

function fire() {
  lastHref = location.href;
  lastState = history.state;
  listeners.forEach((fn) => fn(currentPath(), history.state));
}

function onBrowserNavigation() {
  if (location.href === lastHref && history.state === lastState) return;
  fire();
}

addEventListener('popstate', onBrowserNavigation);
addEventListener('hashchange', onBrowserNavigation);
export const start = fire;
