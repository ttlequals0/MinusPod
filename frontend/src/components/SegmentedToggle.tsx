import { useRef, type ReactNode } from 'react';
import { btnPadY, btnSecondary } from './buttonStyles';
import { focusRing } from './fieldStyles';
import { useGroupDisabled } from './DisabledGroup';

interface SegmentedOption<T extends string | number> {
  value: T;
  label: ReactNode;
  title?: string;
  // Accessible name when the label alone does not say what the segment does.
  ariaLabel?: string;
}

interface SegmentedToggleProps<T extends string | number> {
  options: readonly SegmentedOption<T>[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  // 'settings' is the compact ARIA radio row (roving tabindex, arrow keys);
  // 'toolbar' is the button group in toolbar and popover rows, sized like btnBase.
  variant?: 'settings' | 'toolbar';
  // Toolbar only: stretch the group and its segments to the container width,
  // for a popover row. A toolbar row sizes to its labels so it fits a phone.
  fill?: boolean;
  // Toolbar only: 44 px tall to match a filter row or popover field.
  tall?: boolean;
  disabled?: boolean;
  // Id of a hint describing the whole group.
  describedBy?: string;
  mobileTouchTarget?: boolean;
  // Below sm: segments fill the row with tighter padding, so five choices fit a 320 px phone.
  fillOnPhone?: boolean;
  // Below sm: the choices form a three-column grid filling the row, for six choices that cannot share one
  // 320 px line at a 44 px touch width each.
  gridOnPhone?: boolean;
  // Below 560 px: stack segments vertically at full width.
  stackBelow560?: boolean;
}

const VARIANTS = {
  settings: {
    group: 'inline-flex rounded-lg',
    segment: 'px-3 py-1.5 text-sm',
    divided: true,
  },
  toolbar: {
    group: 'flex rounded shrink-0',
    segment: `inline-flex items-center justify-center ${btnPadY} px-2.5 sm:px-3 text-sm`,
    divided: false,
  },
} as const;

// Phone grid dividers: no left rule at the start of a grid row, a top rule from the second row on.
const gridDivider = (index: number) =>
  `${index % 3 === 0 ? ' max-sm:border-l-0' : ''}${index >= 3 ? ' max-sm:border-t' : ''}`;

// One button group, one selected segment. The focus ring is inset so the
// group's overflow-hidden cannot clip it.
function SegmentedToggle<T extends string | number>({
  options, value, onChange, ariaLabel, variant = 'settings', fill, tall, disabled: ownDisabled,
  describedBy, mobileTouchTarget = false, fillOnPhone = false, gridOnPhone = false, stackBelow560 = false,
}: SegmentedToggleProps<T>) {
  const groupDisabled = useGroupDisabled();
  const disabled = ownDisabled || groupDisabled;
  const buttonRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const isRadio = variant === 'settings';
  const sizing = VARIANTS[variant];
  const selectedFill = isRadio
    ? 'bg-primary/10 text-primary-on-tint font-medium'
    : 'bg-primary text-primary-foreground';

  const selectIndex = (index: number) => {
    onChange(options[index].value);
    // Roving tabindex needs DOM focus to follow the selection: a React
    // re-render alone won't move the browser's actual focus.
    buttonRefs.current[index]?.focus();
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (disabled) return;
    const last = options.length - 1;
    switch (e.key) {
      case 'ArrowLeft':
      case 'ArrowUp':
        e.preventDefault();
        selectIndex(index === 0 ? last : index - 1);
        break;
      case 'ArrowRight':
      case 'ArrowDown':
        e.preventDefault();
        selectIndex(index === last ? 0 : index + 1);
        break;
      case 'Home':
        e.preventDefault();
        selectIndex(0);
        break;
      case 'End':
        e.preventDefault();
        selectIndex(last);
        break;
      default:
        break;
    }
  };

  return (
    <div
      role={isRadio ? 'radiogroup' : 'group'}
      aria-label={ariaLabel}
      aria-describedby={describedBy}
      // Inset outline, not a border, so the group is exactly the segments' height.
      className={`${sizing.group} outline outline-1 -outline-offset-1 outline-border overflow-hidden${fill ? ' w-full' : ''}${fillOnPhone ? ' max-sm:flex max-sm:w-full' : ''}${gridOnPhone ? ' max-sm:grid max-sm:grid-cols-3 max-sm:w-full' : ''}${stackBelow560 ? ' max-[560px]:grid max-[560px]:grid-cols-1 max-[560px]:w-full w-fit' : ''}${tall ? ' h-11' : ''}`}
    >
      {options.map((option, i) => {
        const selected = option.value === value;
        return (
          <button
            key={option.value}
            ref={isRadio ? (el) => { buttonRefs.current[i] = el; } : undefined}
            type="button"
            role={isRadio ? 'radio' : undefined}
            aria-checked={isRadio ? selected : undefined}
            // Selection must reach a screen reader outside the radio pattern too.
            aria-pressed={isRadio ? undefined : selected}
            tabIndex={isRadio ? (selected ? 0 : -1) : undefined}
            aria-label={option.ariaLabel}
            title={option.title}
            // aria-disabled keeps the segments focusable so the group's description is still read.
            aria-disabled={disabled || undefined}
            onClick={() => { if (!disabled) onChange(option.value); }}
            onKeyDown={isRadio ? (e) => handleKeyDown(e, i) : undefined}
            className={`${sizing.segment}${fill ? ' flex-1 min-w-11' : ''}${mobileTouchTarget ? ' max-sm:min-h-11' : ''}${fillOnPhone ? ' max-sm:flex-auto max-sm:px-1' : ''}${stackBelow560 ? ' max-[560px]:w-full max-[560px]:min-h-11' : ''} transition-colors aria-disabled:opacity-50 aria-disabled:cursor-not-allowed ${
              sizing.divided && i > 0 ? 'border-l border-border' : ''
            }${stackBelow560 && i > 0 ? ' max-[560px]:border-t max-[560px]:border-border min-[560px]:border-l min-[560px]:border-border' : ''}${gridOnPhone ? gridDivider(i) : ''} ${selected ? selectedFill : btnSecondary} ${focusRing} focus-visible:ring-inset`}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

export default SegmentedToggle;
