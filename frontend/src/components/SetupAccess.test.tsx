import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { SetupTokenField } from './SetupAccess';

describe('SetupAccess', () => {
  it('guides both Mac and Linux host installs on the file log hint', () => {
    render(
      <SetupTokenField
        value=""
        onChange={vi.fn()}
        disabled={false}
        source="generated"
        logLocation="file"
      />,
    );
    const help = screen.getByText(/on Mac, choose Show Log from the menu bar; otherwise check/);
    expect(help.textContent).toContain('MINUSPOD_LOG_FILE');
  });

  it('marks the setup token as a one-time code so browsers do not save it as a username', () => {
    render(<SetupTokenField value="" onChange={vi.fn()} disabled={false} source="generated" logLocation="file" />);
    expect(document.getElementById('setupToken')!.getAttribute('autocomplete')).toBe('one-time-code');
  });
});
