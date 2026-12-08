// l, I, 1, | and i read alike in many fonts (Ink vs lnk); i joins the set because matching is case-insensitive.
export const foldLookAlikes = (s: string): string => s.toLowerCase().replace(/[i1|]/g, 'l');

export type SponsorMatch = 'exact' | 'prefix' | 'contains';

// How a sponsor name matches a query once look-alike letters are folded; null when it does not.
export function sponsorNameMatch(name: string, query: string): SponsorMatch | null {
  // A query with no letters (an id such as 1) must stay literal, or 1 and | would match every l.
  const fold = /[a-z]/i.test(query) ? foldLookAlikes : (v: string) => v.toLowerCase();
  const n = fold(name);
  const q = fold(query);
  if (n === q) return 'exact';
  if (n.startsWith(q)) return 'prefix';
  return n.includes(q) ? 'contains' : null;
}
