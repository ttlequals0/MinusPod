import { ReactNode } from 'react';
import { Check } from 'lucide-react';
import { useGroupDisabled } from './DisabledGroup';

interface CheckboxProps {
  checked: boolean;
  onChange: (checked: boolean, meta?: { shiftKey: boolean }) => void;
  disabled?: boolean;
  className?: string;
  ariaLabel?: string;
  ariaDescribedBy?: string;
  title?: string;
  /** Text beside the box. Checkbox then renders its own <label>. */
  label?: ReactNode;
  labelClassName?: string;
  /** Set when an ancestor already labels this box; Checkbox then renders a
   *  <span> rather than a <label>, so labels never nest. */
  id?: string;
}

function Checkbox({
  checked, onChange, disabled: ownDisabled, className = '', ariaLabel, ariaDescribedBy, title, label,
  labelClassName = 'text-sm text-foreground', id,
}: CheckboxProps) {
  const groupDisabled = useGroupDisabled();
  const disabled = ownDisabled || groupDisabled;
  const Wrapper = id ? 'span' : 'label';
  return (
    <Wrapper
      className={`relative inline-flex items-center ${label ? 'gap-2 pointer-coarse:min-h-11' : 'pointer-coarse:min-h-11 pointer-coarse:min-w-11 justify-center'} ${disabled ? 'cursor-default opacity-50' : 'cursor-pointer'} ${className}`}
      title={title}
    >
      <input
        id={id}
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked, { shiftKey: (e.nativeEvent as MouseEvent).shiftKey === true })}
        disabled={disabled}
        aria-label={ariaLabel}
        aria-describedby={ariaDescribedBy}
        className="absolute inset-0 m-0 h-full w-full opacity-0 cursor-pointer disabled:cursor-default peer z-10"
      />
      <span className={`h-4 w-4 shrink-0 rounded-sm border-2 transition-colors flex items-center justify-center ${
        checked
          ? 'bg-primary border-primary'
          : `border-muted-foreground/70 bg-transparent ${disabled ? '' : 'hover:border-primary/80'}`
      } peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-1 peer-focus-visible:ring-offset-card`}>
        {checked && (
          <Check className="h-3 w-3 text-primary-foreground" strokeWidth={3} aria-hidden="true" />
        )}
      </span>
      {label && <span className={labelClassName}>{label}</span>}
    </Wrapper>
  );
}

export default Checkbox;
