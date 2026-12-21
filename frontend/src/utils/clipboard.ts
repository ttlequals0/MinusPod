/**
 * Copy text to the clipboard; returns true on success so callers show "Copied" only when it happened.
 * The async clipboard API needs a secure context, so plain http on a LAN uses a hidden input + execCommand.
 */
export async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // fall through to the input fallback
    }
  }
  const active = document.activeElement;
  const previous = active instanceof HTMLElement && active !== document.body ? active : null;
  // Inside an open dialog, a body-level input is outside its focus trap and cannot take focus.
  const host = previous?.closest('[role="dialog"]') ?? document.body;
  const input = document.createElement('input');
  try {
    input.value = text;
    input.readOnly = true; // keeps the iOS keyboard closed
    input.setAttribute('aria-hidden', 'true');
    input.tabIndex = -1;
    // No display:none or visibility:hidden, which block selection; 16px stops iOS zoom.
    input.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;font-size:16px;pointer-events:none';
    host.appendChild(input);
    input.focus({ preventScroll: true });
    input.select();
    input.setSelectionRange(0, text.length); // iOS ignores select() alone
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    input.remove();
    previous?.focus({ preventScroll: true });
  }
}
