import { expect } from 'vitest';

export const MARKUP = '<img src=x onerror=alert(1)><b id="injected-bold">bold</b><script id="injected-script">1</script>';
export const MARKUP_LONG = `Brought to you by Acme ${MARKUP} visit acme.example today for a free trial offer.`;

// The payload must be on screen as characters (text or a form value) and must not have become elements.
export function expectLiteralMarkup(container: ParentNode = document.body) {
  expect(container.querySelector('#injected-bold, #injected-script, img[src="x"], img[onerror]')).toBeNull();
  const fieldValues = Array.from(container.querySelectorAll('input, textarea'))
    .map((el) => (el as HTMLInputElement).value)
    .join('\n');
  const text = (container.textContent ?? '') + '\n' + fieldValues;
  expect(text).toContain('<img src=x onerror=alert(1)>');
  expect(text).toContain('<b id="injected-bold">bold</b>');
}
