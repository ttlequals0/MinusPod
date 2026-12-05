const DOCS_SITE = 'https://docs.minuspod.app';
const DOC_PAGE_RE = /^docs\/([a-z0-9-]+)\.md(#[A-Za-z0-9_-]+)?$/;

export const MARKDOWN_LINK_RE = /(\[[^\]\n]+\]\([^)\s]+\))/g;

/** The href a changelog link target maps to, or null when it must stay plain text. */
export function changelogHref(target: string): string | null {
  const page = DOC_PAGE_RE.exec(target);
  if (page) return `${DOCS_SITE}/${page[1]}/${page[2] ?? ''}`;
  try {
    const url = new URL(target);
    return url.protocol === 'https:' || url.protocol === 'http:' ? target : null;
  } catch {
    return null;
  }
}

/** Label and href of a `[label](target)` token, or null when it is not a usable link. */
export function parseChangelogLink(token: string): { label: string; href: string } | null {
  const match = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(token);
  const href = match ? changelogHref(match[2]) : null;
  return match && href ? { label: match[1], href } : null;
}
