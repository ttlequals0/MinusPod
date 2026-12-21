import type { ReactNode } from 'react';
import { focusRing } from './fieldStyles';

export const externalLinkClass = `text-primary underline hover:no-underline ${focusRing}`;

// className replaces the default link style, for links that sit in a colored or button-sized context.
function ExternalLink({ href, className = externalLinkClass, children }: { href: string; className?: string; children: ReactNode }) {
  return <a href={href} target="_blank" rel="noopener noreferrer" className={className}>{children}</a>;
}

export default ExternalLink;
