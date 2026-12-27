import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SponsorInput } from './SponsorInput';

const SPONSORS = [{ id: 1, name: 'Ink' }, { id: 2, name: 'Acme' }];

function Harness() {
  const [value, setValue] = useState('');
  return <SponsorInput value={value} onChange={setValue} sponsors={SPONSORS} />;
}

describe('SponsorInput look-alike matching', () => {
  it('suggests Ink for lnk and does not offer to create a duplicate', async () => {
    render(<Harness />);
    await userEvent.type(screen.getByRole('combobox'), 'lnk');
    expect(screen.getByRole('option', { name: 'Ink' })).toBeTruthy();
    expect(screen.queryByRole('option', { name: 'Acme' })).toBeNull();
    expect(screen.queryByText(/^Add/)).toBeNull();
  });

  it('still offers to create a name that matches no sponsor', async () => {
    render(<Harness />);
    await userEvent.type(screen.getByRole('combobox'), 'Widgetco');
    expect(screen.getByText('Widgetco', { selector: 'strong' })).toBeTruthy();
  });

  it('offers to create a name that only partly matches a sponsor', async () => {
    render(<Harness />);
    await userEvent.type(screen.getByRole('combobox'), 'lnkwell');
    expect(screen.getByText('lnkwell', { selector: 'strong' })).toBeTruthy();
  });
});
