/**
 * Tests for per-prompt reset wiring in AdReviewerSection (#626): review and
 * resurrect each get their own two-click reset button; the bulk button is
 * unaffected.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, within, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import AdReviewerSection, { type ReviewerState } from './AdReviewerSection';
import { expectGatedByLlm, expectNotGatedByLlm } from '../../test/llmGate';
import { ApiError } from '../../api/client';
import type { ReviewerAudioProbe } from '../../api/types';
import { llmState } from '../../test/llmEnabled';

vi.mock('../../hooks/useLlmEnabled', async () => (await import('../../test/llmEnabled')).llmEnabledMock);
afterEach(() => { llmState.enabled = true; });

function baseReviewer(): ReviewerState {
  return {
    enabled: false,
    provider: 'same_as_pass',
    model: 'same_as_pass',
    maxShift: 60,
    reviewPrompt: 'review text',
    resurrectPrompt: 'resurrect text',
    reviewPromptOverride: '',
    resurrectPromptOverride: '',
    parallelAds: 4,
    audioEnabled: false,
    audioPadding: 30,
    calibrationOnChange: true,
    updatePatterns: true,
    minTrimThreshold: 20,
  };
}

function renderSection(props: Partial<Parameters<typeof AdReviewerSection>[0]> = {}) {
  return render(
    <MemoryRouter><AdReviewerSection
      runsOn="OpenAI gpt-5"
      reviewer={baseReviewer()}
      onChange={vi.fn()}
      onResetPrompts={vi.fn()}
      resetIsPending={false}
      onResetReviewPrompt={vi.fn()}
      onResetResurrectPrompt={vi.fn()}
      {...props}
    /></MemoryRouter>,
  );
}

describe('AdReviewerSection: per-prompt reset', () => {
  it('renders both per-field reset buttons disabled when both prompts are at their default', () => {
    renderSection({ reviewPromptIsDefault: true, resurrectPromptIsDefault: true });
    const resetButtons = screen.getAllByRole('button', { name: 'Reset' });
    expect(resetButtons).toHaveLength(2);
    for (const btn of resetButtons) expect(btn).toHaveProperty('disabled', true);
    expect(screen.getByRole('button', { name: 'Reset reviewer prompts to default' })).toBeDefined();
  });

  it('fires resetPrompt(review) only from the review field', async () => {
    const onResetReviewPrompt = vi.fn();
    const onResetResurrectPrompt = vi.fn();
    const user = userEvent.setup();
    renderSection({
      reviewPromptIsDefault: false,
      resurrectPromptIsDefault: true,
      onResetReviewPrompt,
      onResetResurrectPrompt,
    });
    const [resetBtn] = screen.getAllByRole('button', { name: 'Reset' });
    await user.click(resetBtn);
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Reset' }));
    expect(onResetReviewPrompt).toHaveBeenCalledTimes(1);
    expect(onResetResurrectPrompt).not.toHaveBeenCalled();
  });

  it('fires resetPrompt(resurrect) only from the resurrect field', async () => {
    const onResetReviewPrompt = vi.fn();
    const onResetResurrectPrompt = vi.fn();
    const user = userEvent.setup();
    renderSection({
      reviewPromptIsDefault: true,
      resurrectPromptIsDefault: false,
      onResetReviewPrompt,
      onResetResurrectPrompt,
    });
    const resetBtn = screen.getAllByRole('button', { name: 'Reset' })[1];
    await user.click(resetBtn);
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Reset' }));
    expect(onResetResurrectPrompt).toHaveBeenCalledTimes(1);
    expect(onResetReviewPrompt).not.toHaveBeenCalled();
  });
});

describe('AdReviewerSection: System One cannot review', () => {
  const NOTICE = /does not run while detection uses System One/;

  it('carries no experimental badge and the standard request hint', () => {
    renderSection();
    expect(screen.queryByText(/experimental/i)).toBeNull();
    expect(screen.getByText(/Adds one LLM call per detected ad/)).toBeDefined();
    expect(screen.queryByText(/may send several requests/)).toBeNull();
  });

  it('shows the notice only when the reviewer is on and the API says it cannot run', () => {
    renderSection({ needsLlm: true, reviewer: { ...baseReviewer(), enabled: true } });
    expect(screen.getByText(NOTICE)).toBeDefined();
  });

  it('hides the notice while the reviewer is off or can run', () => {
    renderSection({ needsLlm: true });
    expect(screen.queryByText(NOTICE)).toBeNull();
    renderSection({ needsLlm: false, reviewer: { ...baseReviewer(), enabled: true } });
    expect(screen.queryByText(NOTICE)).toBeNull();
  });
});

describe('AdReviewerSection: runs on', () => {
  it('shows the resolved route read-only, with a link to AI models and no provider or model controls', () => {
    renderSection({ runsOn: 'OpenAI gpt-5' });
    expect(screen.getByTestId('ad-reviewer-runs-on').textContent).toContain('Runs on: OpenAI gpt-5');
    const link = screen.getByRole('link', { name: 'Change in AI models' });
    expect(link.getAttribute('href')).toBe('/#ai-models');
    expect(screen.queryByLabelText('Review provider')).toBeNull();
    expect(screen.queryByLabelText('Review model')).toBeNull();
  });
});

describe('AdReviewerSection: LLM provider None', () => {
  it('disables the reviewer with the reason and skips the model warnings', () => {
    llmState.enabled = false;
    renderSection({ reviewer: { ...baseReviewer(), provider: 'primary', model: '' } });
    expectGatedByLlm(screen.getByLabelText('Enable ad reviewer'));
    expect(screen.queryByText('Choose a model')).toBeNull();
  });

  it('is enabled when the provider is set', () => {
    renderSection();
    expectNotGatedByLlm(screen.getByLabelText('Enable ad reviewer'));
  });
});

describe('AdReviewerSection: recommendation', () => {
  it('shows the Recommended notice when an LLM can run the reviewer and it is off', () => {
    renderSection({ reviewerCanRun: true });
    expect(screen.getByTestId('ad-reviewer-recommended').textContent).toContain('Turn on the ad reviewer');
  });

  it('is hidden when the reviewer is on', () => {
    renderSection({ reviewerCanRun: true, reviewer: { ...baseReviewer(), enabled: true } });
    expect(screen.queryByTestId('ad-reviewer-recommended')).toBeNull();
  });

  it('is hidden when the reviewer cannot run (no LLM or System One)', () => {
    renderSection({ reviewerCanRun: false });
    expect(screen.queryByTestId('ad-reviewer-recommended')).toBeNull();
    renderSection({ reviewerCanRun: true, needsLlm: true });
    expect(screen.queryByTestId('ad-reviewer-recommended')).toBeNull();
  });
});

describe('AdReviewerSection: audio review', () => {
  const probe = (over: Partial<ReviewerAudioProbe>): ReviewerAudioProbe => ({
    state: 'untested', checkedAt: null, provider: 'openai', model: 'gpt-5', message: null, ...over,
  });
  const CHECKED = '2026-12-01T10:00:00Z';

  it('links the switch help to the provider data section and states what is sent', () => {
    renderSection();
    const help = screen.getByText(/Sends short audio clips of candidate ads to your LLM provider/);
    expect(help).toBeDefined();
    expect(help.className).toContain('sm:ml-14');
    expect(help.className).not.toMatch(/(^|\s)ml-14(\s|$)/);
    const link = screen.getByRole('link', { name: 'What is sent to the LLM provider' });
    expect(link.getAttribute('href')).toBe('https://minuspod.app/docs/llm-providers/#what-is-sent-to-the-llm-provider');
  });

  it('toggles the switch through onChange', async () => {
    const onChange = vi.fn();
    renderSection({ onChange });
    await userEvent.setup().click(screen.getByLabelText('Send audio to the ad reviewer'));
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ audioEnabled: true }));
  });

  it('hides Audio padding when audioEnabled is false and shows it when true', () => {
    const { rerender } = renderSection({ reviewer: { ...baseReviewer(), audioEnabled: false } });
    expect(screen.queryByLabelText('Audio padding')).toBeNull();
    expect(screen.getByRole('button', { name: 'Test audio support' })).toBeDefined();
    rerender(
      <MemoryRouter>
        <AdReviewerSection
          runsOn="OpenAI gpt-5"
          reviewer={{ ...baseReviewer(), audioEnabled: true }}
          onChange={vi.fn()}
          onResetPrompts={vi.fn()}
          resetIsPending={false}
          onResetReviewPrompt={vi.fn()}
          onResetResurrectPrompt={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(screen.getByLabelText('Audio padding')).toBeDefined();
  });

  it('clamps padding to 5 to 60 seconds', () => {
    const onChange = vi.fn();
    renderSection({ onChange, reviewer: { ...baseReviewer(), audioEnabled: true } });
    const input = screen.getByLabelText('Audio padding');
    fireEvent.change(input, { target: { value: '90' } });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ audioPadding: 60 }));
    fireEvent.change(input, { target: { value: '2' } });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ audioPadding: 5 }));
  });

  const states: [ReviewerAudioProbe['state'], RegExp][] = [
    ['heard', /^openai gpt-5 heard the test clips\. Checked /],
    ['deaf', /^openai gpt-5 did not tell silence from a tone in the test clips, so no audio is sent\. Checked /],
    ['rejected', /^openai gpt-5 refused the test audio, so no audio is sent\. Checked /],
    ['error', /^The test could not finish for openai gpt-5, so no audio is sent\. Try again\. Checked /],
    ['untested', /^Not tested for the current review model\. Audio is sent only after a test passes\.$/],
  ];
  for (const [state, text] of states) {
    it(`shows the ${state} state`, () => {
      renderSection({ audioProbe: probe({ state, checkedAt: state === 'untested' ? null : CHECKED, message: 'Provider said no' }) });
      const el = screen.getByTestId('reviewer-audio-probe');
      expect(el.getAttribute('data-state')).toBe(state);
      expect(el.querySelector('p')?.textContent).toMatch(text);
      expect(el.textContent).toContain('Provider said no');
    });
  }

  it('disables Test while the form has unsaved changes and renders visible guidance', () => {
    renderSection({ onTestAudio: vi.fn(), audioTestDisabled: true });
    expect(screen.getByRole('button', { name: 'Test audio support' })).toHaveProperty('disabled', true);
    expect(screen.getByText('Save your changes before testing.')).toBeDefined();
  });

  it('runs the test, disables the button meanwhile and shows the result', async () => {
    let resolve!: (p: ReviewerAudioProbe) => void;
    const onTestAudio = vi.fn(() => new Promise<ReviewerAudioProbe>((r) => { resolve = r; }));
    renderSection({ onTestAudio, audioProbe: probe({}) });
    await userEvent.setup().click(screen.getByRole('button', { name: 'Test audio support' }));
    expect(screen.getByRole('button', { name: 'Testing...' })).toHaveProperty('disabled', true);
    resolve(probe({ state: 'heard', checkedAt: CHECKED }));
    expect(await screen.findByText(/heard the test clips/)).toBeDefined();
    expect(screen.getByRole('button', { name: 'Test audio support' })).toHaveProperty('disabled', false);
  });

  it('shows a plain alert message on a 429', async () => {
    const onTestAudio = vi.fn().mockRejectedValue(new ApiError('Rate limited', 429));
    renderSection({ onTestAudio });
    await userEvent.setup().click(screen.getByRole('button', { name: 'Test audio support' }));
    const alert = await screen.findByTestId('reviewer-audio-test-error');
    expect(alert.getAttribute('role')).toBe('alert');
    expect(alert.textContent).toBe('Too many audio tests. Try again in an hour.');
  });
});
