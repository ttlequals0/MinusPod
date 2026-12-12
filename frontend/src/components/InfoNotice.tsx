import type { ReactNode } from 'react';
import { touchTarget } from './buttonStyles';
import { focusRing } from './fieldStyles';

export const NO_LLM_DOCS_URL = 'https://docs.minuspod.app/llm-providers/#running-without-an-llm';
export const REVIEWER_DOCS_URL = 'https://docs.minuspod.app/configuration/#ad-reviewer';

interface InfoNoticeProps {
  children: ReactNode;
  docsHref?: string;
  docsLabel?: string;
  testId?: string;
  className?: string;
}

// Informational callout: primary tint, never a warning. The link keeps the 44 px phone hit box.
export function InfoNotice({ children, docsHref, docsLabel = 'Read more', testId, className = '' }: InfoNoticeProps) {
  return (
    <div
      role="note"
      data-testid={testId}
      className={`rounded-lg border border-primary/30 bg-primary/10 p-3 text-sm text-foreground ${className}`}
    >
      <span>{children}</span>
      {docsHref && (
        <>
          {' '}
          <a
            href={docsHref}
            target="_blank"
            rel="noopener noreferrer"
            className={`${touchTarget} text-primary-on-tint underline whitespace-nowrap ${focusRing}`}
          >
            {docsLabel}
          </a>
        </>
      )}
    </div>
  );
}
