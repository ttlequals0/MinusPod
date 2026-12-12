/**
 * Tests for per-prompt reset wiring in AdReviewerSection (#626): review and
 * resurrect each get their own two-click reset button; the bulk button is
 * unaffected.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import AdReviewerSection, { type ReviewerState } from './AdReviewerSection';
import { expectGatedByLlm, expectNotGatedByLlm } from '../../test/llmGate';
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
