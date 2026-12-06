export const MIN_PASSWORD_LENGTH = 12;

export const isTooShort = (pw: string) => pw.length > 0 && pw.length < MIN_PASSWORD_LENGTH;

// Shared by Settings > Security and the first-run screen; an empty password passes (it removes protection).
export function validateNewPassword(newPassword: string, confirmPassword: string): string | null {
  if (newPassword !== confirmPassword) return 'Passwords do not match.';
  if (isTooShort(newPassword)) return `Password must be at least ${MIN_PASSWORD_LENGTH} characters.`;
  return null;
}
