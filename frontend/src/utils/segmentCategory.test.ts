import { describe, expect, it } from 'vitest';
import { confirmLabel, patternSubjectName, rejectLabel, resolveCategoryAction, segmentCategoryLabel } from './segmentCategory';

describe('segmentCategoryLabel', () => {
  it('returns the display label for a known category', () => {
    expect(segmentCategoryLabel('cross_promo')).toBe('Cross-promo');
  });

  it('falls back to the raw value for an unknown category', () => {
    expect(segmentCategoryLabel('something_new')).toBe('something_new');
  });

  it('returns an empty string when unset', () => {
    expect(segmentCategoryLabel(undefined)).toBe('');
    expect(segmentCategoryLabel(null)).toBe('');
    expect(segmentCategoryLabel('')).toBe('');
  });
});

describe('confirmLabel', () => {
  it('calls a sponsor or uncategorized marker an ad', () => {
    expect(confirmLabel('sponsor')).toBe('Confirm');
    expect(confirmLabel(undefined)).toBe('Confirm');
    expect(confirmLabel(null)).toBe('Confirm');
    expect(confirmLabel('')).toBe('Confirm');
  });

  it('names any other category instead of calling it an ad', () => {
    expect(confirmLabel('interaction')).toBe('Confirm interaction');
    expect(confirmLabel('self_promo')).toBe('Confirm self-promo');
    expect(confirmLabel('cross_promo')).toBe('Confirm cross-promo');
    expect(confirmLabel('intro')).toBe('Confirm intro');
  });

  it('falls back to ad for a category the frontend does not know', () => {
    expect(confirmLabel('something_new')).toBe('Confirm');
  });
});

describe('rejectLabel', () => {
  it('reads Not ad for sponsor and uncategorized markers', () => {
    expect(rejectLabel('sponsor')).toBe('Not ad');
    expect(rejectLabel(undefined)).toBe('Not ad');
    expect(rejectLabel(null)).toBe('Not ad');
    expect(rejectLabel('')).toBe('Not ad');
  });

  it('reads Keep for any other known category', () => {
    expect(rejectLabel('interaction')).toBe('Keep');
    expect(rejectLabel('self_promo')).toBe('Keep');
    expect(rejectLabel('intro')).toBe('Keep');
  });

  it('falls back to Not ad for a category the frontend does not know', () => {
    expect(rejectLabel('something_new')).toBe('Not ad');
  });
});

describe('resolveCategoryAction', () => {
  const actions = { sponsor: 'remove', intro: 'keep', recap: 'mark' } as const;

  it('looks a known category up in the feed actions', () => {
    expect(resolveCategoryAction('intro', actions)).toBe('keep');
    expect(resolveCategoryAction('recap', actions)).toBe('mark');
  });

  it('resolves an unset or unknown category as sponsor', () => {
    expect(resolveCategoryAction(null, actions)).toBe('remove');
    expect(resolveCategoryAction('', actions)).toBe('remove');
    expect(resolveCategoryAction('something_new', actions)).toBe('remove');
  });

  it('is null while the actions are unknown', () => {
    expect(resolveCategoryAction('intro', null)).toBeNull();
    expect(resolveCategoryAction('outro', actions)).toBeNull();
  });
});

describe('patternSubjectName', () => {
  it('returns the sponsor when set', () => {
    expect(patternSubjectName('Acme', 'outro')).toBe('Acme');
  });

  it('names a nameless show-tier pattern by its category label', () => {
    for (const [category, label] of [['intro', 'Intro'], ['outro', 'Outro'], ['recap', 'Recap'], ['interaction', 'Interaction']]) {
      expect(patternSubjectName(null, category)).toBe(label);
    }
  });

  it('names a sponsorless self-promotion pattern by its category', () => {
    expect(patternSubjectName(undefined, 'self_promo')).toBe('Self-promo');
  });

  it('names an unnamed SponsorBlock sponsor pattern Sponsor read, and only that source', () => {
    expect(patternSubjectName(null, 'sponsor', 'sponsorblock')).toBe('Sponsor read');
    expect(patternSubjectName('Acme', 'sponsor', 'sponsorblock')).toBe('Acme');
    expect(patternSubjectName(null, 'sponsor', 'local')).toBeNull();
    expect(patternSubjectName(null, 'cross_promo', 'sponsorblock')).toBeNull();
  });

  it('returns null for a nameless pattern that needs a name', () => {
    expect(patternSubjectName(null, 'sponsor')).toBeNull();
    expect(patternSubjectName('', 'cross_promo')).toBeNull();
    expect(patternSubjectName(null, undefined)).toBeNull();
    expect(patternSubjectName(null, 'something_new')).toBeNull();
  });
});
