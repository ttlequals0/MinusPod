import { ThumbsDown, ThumbsUp } from 'lucide-react';
import { DemoDisabled } from './DemoDisabled';
import { btnOutline, btnSuccess, btnDestructive } from './buttonStyles';

export type VoteKind = 'up' | 'down';

interface Props {
  groupLabel: string;
  current: VoteKind | null;
  sizeClass: string;
  disabled: boolean;
  // Visible button text; when absent the buttons are icon-only and need ariaLabel.
  text?: Record<VoteKind, string>;
  ariaLabel?: (kind: VoteKind) => string;
  title: (kind: VoteKind) => string;
  // When true the pressed button is inert.
  lockPressed?: boolean;
  onPress: (kind: VoteKind) => void;
}

const tone = (current: VoteKind | null, kind: VoteKind) =>
  current !== kind ? btnOutline : kind === 'up' ? btnSuccess : btnDestructive;

// The up and down thumb buttons shared by the AdSieve and SponsorBlock vote controls.
export function VoteThumbs({ groupLabel, current, sizeClass, disabled, text, ariaLabel, title, lockPressed, onPress }: Props) {
  return (
    <div role="group" aria-label={groupLabel} className="flex items-center gap-1.5">
      {(['up', 'down'] as const).map((kind) => {
        const Icon = kind === 'up' ? ThumbsUp : ThumbsDown;
        return (
          <DemoDisabled key={kind}>
            <button
              type="button"
              aria-pressed={current === kind}
              aria-label={text ? undefined : ariaLabel?.(kind)}
              title={title(kind)}
              disabled={disabled || (lockPressed === true && current === kind)}
              onClick={() => onPress(kind)}
              className={`${sizeClass} ${tone(current, kind)}`}
            >
              <Icon className={`h-4 w-4 shrink-0 ${current === kind ? 'fill-current' : ''}`} aria-hidden="true" />
              {text?.[kind]}
            </button>
          </DemoDisabled>
        );
      })}
    </div>
  );
}
