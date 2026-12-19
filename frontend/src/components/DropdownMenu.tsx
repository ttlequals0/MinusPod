import { ReactNode, useId, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import { usePopoverTabs } from '../hooks/usePopover';
import { focusRing } from './fieldStyles';
import Popover from './Popover';

export interface DropdownMenuItem {
  title: string;
  subtitle?: string;
  onClick?: () => void;
  disabled?: boolean;
  /** Adds radio-menu semantics and a visible mark for the selected value. */
  checked?: boolean;
  /** Native tooltip on the item. */
  tooltip?: string;
  /** Renders a link instead of a button; onClick still runs when set. */
  href?: string;
  /** Adds the download attribute to a link item. */
  download?: boolean;
  /** Destructive text colour. */
  destructive?: boolean;
}

interface DropdownMenuProps {
  triggerLabel: ReactNode;
  triggerClassName: string;
  items: DropdownMenuItem[];
  disabled?: boolean;
  /** Native tooltip on the trigger. */
  title?: string;
  /** Accessible name; only for a trigger with no visible text at some breakpoint. */
  ariaLabel?: string;
  chevronClassName?: string;
  /** Which menu edge aligns to the trigger. `auto` (default) opens leftward when
   *  the menu fits on the trigger's left, otherwise rightward; `left`/`right` force a side. */
  align?: 'left' | 'right' | 'auto';
  /** Set false to align phone menus to their anchor instead of centering. */
  centerOnMobile?: boolean;
  /** Classes for the wrapper around the trigger; layout callers use it to stretch the trigger. */
  rootClassName?: string;
}

const ROVING_KEYS = ['ArrowDown', 'ArrowUp', 'Home', 'End'];

function DropdownMenu({
  triggerLabel,
  triggerClassName,
  items,
  disabled,
  title,
  ariaLabel,
  chevronClassName = 'w-4 h-4',
  align = 'auto',
  centerOnMobile,
  rootClassName = 'min-w-0',
}: DropdownMenuProps) {
  const menuId = useId();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  // A trigger that becomes disabled (a mutation started elsewhere) must not leave
  // an open menu behind it, nor pop that menu back open once it is re-enabled.
  if (disabled && open) setOpen(false);
  const isOpen = open && !disabled;

  const { controls, closeAndRefocus, triggerProps, popoverProps } = usePopoverTabs({
    open: isOpen, setOpen, triggerRef,
  });

  // Arrow keys walk the enabled items and wrap; Home/End jump to the ends.
  const onItemKeyDown = (e: ReactKeyboardEvent) => {
    if (!ROVING_KEYS.includes(e.key)) return;
    e.preventDefault();
    const enabled = controls();
    if (!enabled.length) return;
    const pos = enabled.indexOf(document.activeElement as HTMLElement);
    const next = e.key === 'Home' ? 0
      : e.key === 'End' ? enabled.length - 1
        : pos + (e.key === 'ArrowDown' ? 1 : -1);
    enabled[(next + enabled.length) % enabled.length].focus();
  };

  return (
    <div ref={rootRef} className={rootClassName}>
      <button
        ref={triggerRef}
        {...triggerProps}
        onClick={() => setOpen((o) => !o)}
        disabled={disabled}
        className={`${triggerClassName} ${focusRing}`}
        title={title}
        aria-label={ariaLabel}
        aria-haspopup="menu"
      >
        {triggerLabel}
        <ChevronDown className={`${chevronClassName} shrink-0 transition-transform ${isOpen ? 'rotate-180' : ''}`} />
      </button>
      <Popover
        open={isOpen}
        anchorRef={rootRef}
        align={align}
        centerOnMobile={centerOnMobile}
        role="menu"
        className="w-56"
        {...popoverProps}
      >
        {isOpen && items.map((item, i) => {
          const isFirst = i === 0;
          const isLast = i === items.length - 1;
          const asLink = !!item.href && !item.disabled;
          const cls = [
            'w-full px-4 py-2 text-left hover:bg-accent transition-colors',
            asLink ? 'block touch-target' : '',
            'disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-transparent',
            item.checked !== undefined ? 'min-h-11 sm:min-h-0' : '',
            isFirst ? 'rounded-t-lg' : '',
            isLast ? 'rounded-b-lg' : '',
            isFirst ? '' : 'border-t border-border',
          ].filter(Boolean).join(' ');
          // A link item's click must not be default-prevented, or the download never starts.
          const ItemTag = asLink ? 'a' : 'button';
          return (
            <ItemTag
              key={item.title}
              role={item.checked === undefined ? 'menuitem' : 'menuitemradio'}
              aria-checked={item.checked}
              href={asLink ? item.href : undefined}
              download={asLink && item.download ? true : undefined}
              disabled={asLink ? undefined : item.disabled}
              aria-labelledby={item.disabled && item.subtitle ? `${menuId}-title-${i}` : undefined}
              aria-describedby={item.disabled && item.subtitle ? `${menuId}-sub-${i}` : undefined}
              title={item.tooltip}
              onClick={() => {
                closeAndRefocus();
                item.onClick?.();
              }}
              onKeyDown={onItemKeyDown}
              className={`${cls} ${focusRing}`}
            >
              <span className="flex items-center gap-2">
                <span id={`${menuId}-title-${i}`} className={`min-w-0 flex-1 text-sm font-medium ${item.destructive ? 'text-destructive' : 'text-foreground'}`}>{item.title}</span>
                {item.checked && <Check className="h-4 w-4 shrink-0" aria-hidden="true" />}
              </span>
              {item.subtitle && <span id={`${menuId}-sub-${i}`} className="block text-xs text-muted-foreground">{item.subtitle}</span>}
            </ItemTag>
          );
        })}
      </Popover>
    </div>
  );
}

export default DropdownMenu;
