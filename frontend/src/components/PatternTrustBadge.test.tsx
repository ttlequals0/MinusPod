import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { trustBadgeItem } from './PatternTrustBadge';

describe('trustBadgeItem', () => {
  it('has no item for active or an absent trust', () => {
    expect(trustBadgeItem('active')).toBeNull();
    expect(trustBadgeItem()).toBeNull();
  });

  it('builds a warning-toned Stale item', () => {
    const item = trustBadgeItem('stale');
    expect(item?.key).toBe('stale');
    expect(item?.label).toBe('Stale');
    render(<>{item?.node}</>);
    expect((screen.getByText('Stale').parentElement as HTMLElement).className).toContain('text-warning');
  });

  it('builds a neutral Unproven item', () => {
    const item = trustBadgeItem('unproven');
    expect(item?.key).toBe('unproven');
    render(<>{item?.node}</>);
    expect((screen.getByText('Unproven').parentElement as HTMLElement).className).toContain('bg-muted text-secondary-foreground');
  });
});
