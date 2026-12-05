import { expect, type Locator, type Page } from '@playwright/test';

interface RowOptions {
  // The box the group lives in; needed with minFill.
  container?: Locator;
  // Share of the container width the group must span, for rows meant to fill it on phones.
  minFill?: number;
  label?: string;
}

// The controls share one line (centres within 2 px) and, with minFill, span that share of the container.
export async function expectSingleRow(controls: Locator[], { container, minFill, label = 'controls' }: RowOptions = {}) {
  // One synchronous read: a font swap re-centring a dialog between awaits would otherwise offset the controls.
  const handles = await Promise.all(controls.map((control) => control.elementHandle()));
  const outerHandle = container ? await container.elementHandle() : null;
  const { boxes, fits, outerWidth } = await controls[0].page().evaluate(({ els, outer }) => ({
    boxes: els.map((el) => el.getBoundingClientRect().toJSON() as DOMRect),
    fits: els.map((el) => el.matches('input, select, textarea') || el.scrollWidth <= el.clientWidth + 1),
    outerWidth: outer ? outer.getBoundingClientRect().width : 0,
  }), { els: handles, outer: outerHandle });
  fits.forEach((ok) => expect(ok, `${label}: a label is clipped`).toBe(true));
  const mids = boxes.map((b) => b.y + b.height / 2);
  expect(Math.max(...mids) - Math.min(...mids), `${label} share one line: centres ${mids.map((m) => m.toFixed(1)).join(', ')}`).toBeLessThanOrEqual(2);
  if (minFill !== undefined) {
    const span = Math.max(...boxes.map((b) => b.x + b.width)) - Math.min(...boxes.map((b) => b.x));
    expect(span / outerWidth, `${label} use the row: ${span.toFixed(1)} of ${outerWidth.toFixed(1)} px`).toBeGreaterThanOrEqual(minFill);
  }
}

// Visible button groups whose controls sit on more than one line, for audits.
export async function wrappedGroups(root: Locator | Page): Promise<string[]> {
  const scope = 'locator' in root && !('goto' in root) ? root : (root as Page).locator('body');
  return scope.evaluate((rootEl) => {
    const out: string[] = [];
    const isAction = (el: Element) => el.matches('button, a[href], [role="button"]') && (el as HTMLElement).offsetWidth > 0;
    for (const parent of Array.from(rootEl.querySelectorAll<HTMLElement>('*'))) {
      const cs = getComputedStyle(parent);
      // A set of toggle chips is not a button row and may wrap.
      if (!/flex|grid/.test(cs.display) || cs.flexDirection.startsWith('column') || parent.hasAttribute('data-chip-set')) continue;
      const kids = Array.from(parent.children).map((k) => (isAction(k) ? k : k.querySelector('button, a[href]'))).filter((k): k is Element => !!k && isAction(k));
      if (kids.length < 2) continue;
      const mids = kids.map((k) => { const r = k.getBoundingClientRect(); return r.top + r.height / 2; });
      if (Math.max(...mids) - Math.min(...mids) > 2) {
        out.push(`${(parent.getAttribute('class') ?? parent.tagName).slice(0, 60)} :: ${kids.map((k) => (k.textContent ?? '').trim().slice(0, 24)).join(' | ')}`);
      }
    }
    return out;
  });
}
