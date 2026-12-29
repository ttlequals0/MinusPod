import type { ComponentPropsWithRef } from 'react';

export const PASSWORD_MANAGER_IGNORE = {
  'data-1p-ignore': '',
  'data-bwignore': 'true',
  'data-lpignore': 'true',
  'data-form-type': 'other',
  'data-protonpass-ignore': 'true',
} as const;

export function supportsTextSecurity(): boolean {
  return (
    typeof CSS !== 'undefined' &&
    typeof CSS.supports === 'function' &&
    CSS.supports('-webkit-text-security', 'disc')
  );
}

export type SecretInputProps = Omit<ComponentPropsWithRef<'input'>, 'type' | 'autoComplete'> & {
  revealed?: boolean;
};

/**
 * Secret/API-key input that uses CSS `-webkit-text-security: disc` on a `type="text"` field
 * in Chromium/Edge/Safari so password managers do not autofill or offer password updates.
 * Falls back to `type="password" autoComplete="new-password"` where unsupported (Firefox).
 */
function SecretInput({ revealed = false, className, ...rest }: SecretInputProps) {
  const useTextSecurity = supportsTextSecurity();
  const masked = !revealed;
  const type = masked && !useTextSecurity ? 'password' : 'text';
  const autoComplete = type === 'password' ? 'new-password' : 'off';
  const classes = [masked && useTextSecurity ? 'secret-masked' : '', className].filter(Boolean).join(' ') || undefined;

  return (
    <input
      {...rest}
      type={type}
      autoComplete={autoComplete}
      spellCheck={false}
      autoCorrect="off"
      autoCapitalize="off"
      {...PASSWORD_MANAGER_IGNORE}
      className={classes}
    />
  );
}

export default SecretInput;
