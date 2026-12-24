import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { vi } from 'vitest';
import { describe, expect, it } from 'vitest';
import Checkbox from './Checkbox';
import { DisabledGroupContext } from './DisabledGroup';

describe('Checkbox', () => {
  it('is unchanged outside a disabled group', () => {
    render(<Checkbox checked={false} onChange={() => {}} label="Refine" />);
    const label = screen.getByText('Refine').closest('label')!;
    expect(label.className).toContain('cursor-pointer');
    expect(label.className).not.toContain('opacity-50');
  });

  it('is dimmed with a default cursor inside a disabled group', () => {
    render(
      <DisabledGroupContext.Provider value>
        <Checkbox checked={false} onChange={() => {}} label="Refine" />
      </DisabledGroupContext.Provider>,
    );
    const label = screen.getByText('Refine').closest('label')!;
    expect(label.className).toContain('cursor-default');
    expect(label.className).toContain('opacity-50');
    expect(label.querySelector('input')!.disabled).toBe(true);
  });

  describe('shift meta', () => {
    it('reports shiftKey false on click and true on shift-click', async () => {
      const user = userEvent.setup();
      const onChange = vi.fn();
      render(<Checkbox checked={false} onChange={onChange} ariaLabel="Pick" />);
      const input = screen.getByRole('checkbox', { name: 'Pick' });
      await user.click(input);
      expect(onChange).toHaveBeenLastCalledWith(true, { shiftKey: false });
      await user.keyboard('{Shift>}');
      await user.click(input);
      await user.keyboard('{/Shift}');
      expect(onChange).toHaveBeenLastCalledWith(true, { shiftKey: true });
    });

    it('reports shiftKey on a label click', async () => {
      const user = userEvent.setup();
      const onChange = vi.fn();
      render(<Checkbox checked={false} onChange={onChange} label="Refine" />);
      await user.keyboard('{Shift>}');
      await user.click(screen.getByText('Refine'));
      await user.keyboard('{/Shift}');
      expect(onChange).toHaveBeenLastCalledWith(true, { shiftKey: true });
    });

    it('reports shiftKey on Space and Shift+Space', async () => {
      const user = userEvent.setup();
      const onChange = vi.fn();
      render(<Checkbox checked={false} onChange={onChange} ariaLabel="Pick" />);
      screen.getByRole('checkbox', { name: 'Pick' }).focus();
      await user.keyboard(' ');
      expect(onChange).toHaveBeenLastCalledWith(true, { shiftKey: false });
      await user.keyboard('{Shift>} {/Shift}');
      expect(onChange).toHaveBeenLastCalledWith(true, { shiftKey: true });
    });
  });
});
