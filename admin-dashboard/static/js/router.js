// Hash routes without identifiers. Ids travel in history.state, never in the URL.
const listeners = new Set();
const WRAP_KEY = '__routerIdx';
let lastHref = '';
let lastIdx = 0;
let guard = null;
let guarding = false;

const isWrapped = (state) => Boolean(state && typeof state === 'object' && WRAP_KEY in state);
const readIdx = (state) => (isWrapped(state) ? state[WRAP_KEY] : null);
const unwrap = (state) => (isWrapped(state) ? state.data : state);
const wrap = (idx, data) => ({ [WRAP_KEY]: idx, data: data ?? null });

const currentPath = () => location.hash.replace(/^#/, '') || '/overview';
export const currentState = () => unwrap(history.state);
export function setNavigationGuard(isDirty, confirmLeave) {
  guard = isDirty && confirmLeave ? { isDirty, confirmLeave } : null;
}

async function allowLeave() {
  if (!guard?.isDirty()) return true;
  if (guarding) return false;
  guarding = true;
  try {
    if (!(await guard.confirmLeave())) return false;
    guard = null;
    return true;
  } finally {
    guarding = false;
  }
}

export async function navigate(path, state = null) {
  if (currentPath() === path && state == null && currentState() == null) return;
  if (!(await allowLeave())) return;
  history.pushState(wrap(lastIdx + 1, state), '', `#${path}`);
  fire();
}

export function replaceState(state) {
  history.replaceState(wrap(lastIdx, state), '');
}

export const onRouteChange = (fn) => listeners.add(fn);

function ensureIndexed() {
  const idx = readIdx(history.state);
  if (idx != null) return idx;
  const nextIdx = lastHref ? lastIdx + 1 : 0;
  history.replaceState(wrap(nextIdx, history.state), '');
  return nextIdx;
}

function fire() {
  lastIdx = ensureIndexed();
  lastHref = location.href;
  const data = unwrap(history.state);
  listeners.forEach((fn) => fn(currentPath(), data));
}

async function onBrowserNavigation() {
  const curIdx = readIdx(history.state);
  if (location.href === lastHref && curIdx === lastIdx) return;
  if (guarding) return;
  if (!(await allowLeave())) {
    const landedIdx = readIdx(history.state);
    if (landedIdx != null && landedIdx !== lastIdx) history.go(lastIdx - landedIdx);
    else if (landedIdx == null) history.back();
    return;
  }
  fire();
}

document.addEventListener('click', (e) => {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const link = e.target instanceof Element ? e.target.closest('a[href^="#/"]') : null;
  if (!link || link.target) return;
  e.preventDefault();
  navigate(link.getAttribute('href').slice(1));
});

addEventListener('popstate', onBrowserNavigation);
addEventListener('hashchange', onBrowserNavigation);
export const start = fire;
