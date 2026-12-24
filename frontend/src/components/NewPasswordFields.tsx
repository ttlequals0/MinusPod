import { inputBase, invalidField, labelBase } from './fieldStyles';
import { isTooShort } from '../utils/passwordRules';

interface NewPasswordFieldsProps {
  newPassword: string;
  confirmPassword: string;
  onNewPasswordChange: (value: string) => void;
  onConfirmPasswordChange: (value: string) => void;
  error: string | null;
  disabled: boolean;
  newLabel: string;
  newPlaceholder?: string;
  errorId: string;
  autoFocus?: boolean;
}

// New and confirm password inputs shared by Settings > Security and the first-run screen.
function NewPasswordFields({
  newPassword, confirmPassword, onNewPasswordChange, onConfirmPasswordChange,
  error, disabled, newLabel, newPlaceholder, errorId, autoFocus,
}: NewPasswordFieldsProps) {
  const describedBy = error ? errorId : undefined;
  return (
    <>
      <div>
        <label htmlFor="newPassword" className={labelBase}>{newLabel}</label>
        <input
          type="password"
          id="newPassword"
          aria-invalid={!!error && isTooShort(newPassword)}
          disabled={disabled}
          aria-describedby={describedBy}
          autoComplete="new-password"
          autoFocus={autoFocus}
          value={newPassword}
          onChange={(e) => onNewPasswordChange(e.target.value)}
          placeholder={newPlaceholder}
          className={`${inputBase} ${invalidField} w-full`}
        />
      </div>
      <div>
        <label htmlFor="confirmPassword" className={labelBase}>Confirm password</label>
        <input
          type="password"
          id="confirmPassword"
          aria-invalid={!!error && newPassword !== confirmPassword}
          disabled={disabled}
          aria-describedby={describedBy}
          autoComplete="new-password"
          value={confirmPassword}
          onChange={(e) => onConfirmPasswordChange(e.target.value)}
          className={`${inputBase} ${invalidField} w-full`}
        />
      </div>
    </>
  );
}

export default NewPasswordFields;
