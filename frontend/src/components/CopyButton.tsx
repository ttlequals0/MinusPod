import { Check, Copy } from 'lucide-react';
import DropdownMenu from './DropdownMenu';
import { copyText } from '../utils/clipboard';
import { useTransientState } from '../hooks/useTransientState';
import { btnGhost, btnPrimary, btnSecondary } from './buttonStyles';
import { focusRing } from './fieldStyles';

interface CopyButtonProps {
  text: string;
  label?: string;
  copiedLabel?: string;
  variant?: 'ghost' | 'secondary' | 'primary';
  // Dialog primary buttons carry no icon.
  hideIcon?: boolean;
  className?: string;
  copiedClassName?: string;
  labelClassName?: string;
  hideLabelOnMobile?: boolean;
  // The Culvert address of the same feed; when set, the button opens a menu of local and remote.
  remoteText?: string | null;
  // Wrapper classes of the menu variant, so a caller's layout reaches the trigger.
  menuClassName?: string;
}

function CopyButton({
  text,
  label = 'Copy URL',
  copiedLabel = 'Copied',
  variant = 'ghost',
  hideIcon = false,
  className = '',
  copiedClassName = 'text-success',
  labelClassName = 'text-xs',
  hideLabelOnMobile = false,
  remoteText = null,
  menuClassName = 'min-w-0',
}: CopyButtonProps) {
  const [copied, setCopied] = useTransientState(false, 2000);
  const [failed, setFailed] = useTransientState(false, 4000);

  const handleCopy = async (value = text) => {
    setFailed(false);
    if (await copyText(value)) setCopied(true);
    else setFailed(true);
  };

  const labelClass = hideLabelOnMobile
    ? `hidden sm:inline ${labelClassName}`
    : labelClassName;

  // The menu variant has a chevron too, so the icon-only phone box is wider than 32 px.
  const remote = remoteText || null;
  const menu = remote !== null;
  const baseClass = hideLabelOnMobile
    ? menu
      ? 'inline-flex items-center justify-center gap-1 h-8 px-1.5 sm:px-2 rounded'
      : 'inline-flex items-center justify-center gap-1.5 h-8 w-8 sm:w-auto sm:px-2 rounded'
    : 'inline-flex items-center justify-center gap-1.5 rounded';

  const buttonClass = `${baseClass} transition-colors ${
    copied
      ? `${variant === 'ghost' ? '' : 'bg-secondary '}${copiedClassName}`
      : variant === 'primary' ? btnPrimary : variant === 'secondary' ? btnSecondary : btnGhost
  } ${className}`;
  const shownLabel = failed ? 'Copy failed. Try again.' : copied ? copiedLabel : label;
  const failedLabelClass = /\bsr-only\b/.test(labelClassName) ? 'text-xs' : labelClassName;
  const content = (
    <>
      {hideIcon ? null : copied ? <Check className="w-4 h-4 animate-scale-in" aria-hidden="true" /> : <Copy className="w-4 h-4" aria-hidden="true" />}
      <span className={failed ? failedLabelClass : labelClass}>{failed ? 'Copy failed' : copied ? copiedLabel : label}</span>
    </>
  );

  return (
    <>
    {remote ? (
      <DropdownMenu
        triggerLabel={content}
        triggerClassName={buttonClass}
        chevronClassName="w-3.5 h-3.5"
        ariaLabel={hideLabelOnMobile ? shownLabel : undefined}
        title={shownLabel}
        align="auto"
        rootClassName={menuClassName}
        items={[
          { title: 'Copy local feed', subtitle: 'For apps on your network', onClick: () => void handleCopy(text) },
          { title: 'Copy remote feed', subtitle: 'Works anywhere through Culvert', onClick: () => void handleCopy(remote) },
        ]}
      />
    ) : (
      <button
        type="button"
        onClick={() => void handleCopy()}
        className={`${buttonClass} ${focusRing}`}
        title={shownLabel}
        aria-label={shownLabel}
      >
        {content}
      </button>
    )}
    <span role="status" className="sr-only">{failed ? 'Copy failed. Try again.' : copied ? copiedLabel : ''}</span>
    </>
  );
}

export default CopyButton;
