// Tailwind reads class names as literals, so each width lives here as a full/short pair instead of being built at run time.
// Every width is a container width: the nearest `@container` ancestor decides, not the viewport.
const LABEL_WIDTHS = {
  // Protect on a card: the vote pair (44 px floor each) plus 9.4rem for the full label.
  protect: { full: 'hidden @min-[calc(9.4rem+max(44px,2.5rem)*2)]:inline', short: '@min-[calc(9.4rem+max(44px,2.5rem)*2)]:hidden' },
  github: { full: 'hidden @min-[21rem]:inline', short: '@min-[21rem]:hidden' },
  // Review step buttons that share a row with the send button.
  review: { full: 'hidden @min-[28rem]:inline', short: '@min-[28rem]:hidden' },
} as const;

export type LabelWidth = keyof typeof LABEL_WIDTHS;

// The full label shows where `at` has room and `short` below it; the short span is hidden from assistive tech,
// so give the control an aria-label with the full text.
export function ResponsiveLabel({ full, short, at }: { full: string; short: string; at: LabelWidth }) {
  return (
    <>
      <span className={LABEL_WIDTHS[at].full}>{full}</span>
      <span aria-hidden="true" className={LABEL_WIDTHS[at].short}>{short}</span>
    </>
  );
}
