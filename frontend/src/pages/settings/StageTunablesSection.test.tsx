/**
 * Tests for the "Do not send temperature" operator override toggle in the
 * LLM Tunables section.
 */
import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import StageTunablesSection from './StageTunablesSection';
import type { LlmProvider, UpdateSettingsPayload } from '../../api/types';
import { baseDefaults, baseTunables } from './tunablesTestFixtures';
import { expectGatedByLlm, expectNotGatedByLlm } from '../../test/llmGate';
import { hasUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { llmState, setLlmEnabled } from '../../test/llmEnabled';

vi.mock('../../hooks/useLlmEnabled', async () => (await import('../../test/llmEnabled')).llmEnabledMock);
afterEach(() => { llmState.enabled = true; });

// openai-compatible renders the reasoning field as a <select> (not a number
// input), so each stage block contributes exactly two number inputs
// (Temperature, then Max tokens) in a stable, predictable order.
function Harness({
  llmEnabled = true,
  omitTemperature = false,
  failedWindowRatio = 0.25,
  onSave = () => {},
  llmProvider = 'openai-compatible',
  detectionProvider = '',
  verificationProvider = '',
  chaptersProvider = '',
  reviewProvider = '',
  reviewRoutes,
  reasoningFallbackLevel = 'auto',
}: {
  reasoningFallbackLevel?: string;
  failedWindowRatio?: number;
  llmEnabled?: boolean;
  omitTemperature?: boolean;
  onSave?: (payload: UpdateSettingsPayload) => void;
  llmProvider?: LlmProvider;
  detectionProvider?: string;
  verificationProvider?: string;
  chaptersProvider?: string;
  reviewProvider?: string;
  reviewRoutes?: { provider: string; model: string }[];
}) {
  setLlmEnabled(llmEnabled);
  return (
    <StageTunablesSection
      tunables={baseTunables}
      defaults={baseDefaults}
      llmProvider={llmProvider}
      detectionProvider={detectionProvider}
      verificationProvider={verificationProvider}
      chaptersProvider={chaptersProvider}
      reviewProvider={reviewProvider}
      reviewRoutes={reviewRoutes}
      onSave={onSave}
      saveIsPending={false}
      saveIsSuccess={false}
      saveError={null}
      parallelWindows={4}
      parallelWindowsDefault={4}
      failedWindowRatio={failedWindowRatio}
      failedWindowRatioDefault={0.25}
      omitTemperature={omitTemperature}
      reasoningFallbackLevel={reasoningFallbackLevel}
      reasoningFallbackLevelDefault="auto"
    />
  );
}

describe('StageTunablesSection: Reasoning fallback level', () => {
  const select = () => screen.getByRole('combobox', { name: 'Reasoning fallback level' }) as HTMLSelectElement;
  const reset = () => within(select().parentElement!).getByRole('button', { name: 'Reset' }) as HTMLButtonElement;

  it('offers the three options with Automatic selected and marked as the default', () => {
    render(<Harness />);
    expect([...select().options].map((o) => [o.value, o.textContent])).toEqual([
      ['auto', 'Automatic'], ['low', 'Low effort first'], ['none', 'Reasoning off'],
    ]);
    expect(select().value).toBe('auto');
    expect(screen.getByText(/Default: Automatic\./)).toBeTruthy();
    expect(select().getAttribute('aria-describedby')).toBeTruthy();
    expect(reset().disabled).toBe(true);
  });

  it.each([['low'], ['none']])('saves only the changed value for %s', async (value) => {
    const saved: UpdateSettingsPayload[] = [];
    render(<Harness onSave={(p) => saved.push(p)} />);
    await userEvent.selectOptions(select(), value);
    await userEvent.click(screen.getByRole('button', { name: 'Save LLM tunables' }));
    expect(saved).toEqual([{ reasoningFallbackLevel: value }]);
  });

  it('shows a saved value and Reset puts it back to Automatic without a pending change', async () => {
    render(<Harness reasoningFallbackLevel="none" />);
    expect(select().value).toBe('none');
    expect(reset().disabled).toBe(false);
    await userEvent.click(reset());
    expect(select().value).toBe('auto');
    expect(reset().disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Save LLM tunables' }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe('StageTunablesSection: Failed window limit', () => {
  const input = () => screen.getByLabelText('Failed window limit') as HTMLInputElement;

  afterEach(() => localStorage.clear());

  it('shows the fraction as a whole percent with its help text', () => {
    render(<Harness failedWindowRatio={0.4} />);
    expect(input().value).toBe('40');
    expect(screen.getByText('0 to 100 percent. Default 25. A detection pass fails when more than this share of its windows fail.')).toBeTruthy();
  });

  it('sends an edited percent as a 0 to 1 fraction and nothing else', async () => {
    const saved: UpdateSettingsPayload[] = [];
    render(<Harness onSave={(p) => saved.push(p)} />);
    await userEvent.click(screen.getByRole('button', { name: 'LLM tunables' }));
    await userEvent.clear(input());
    await userEvent.type(input(), '40');
    await userEvent.click(screen.getByRole('button', { name: 'Save LLM tunables' }));
    expect(saved).toEqual([{ adDetectionMaxFailedWindowRatio: 0.4 }]);
  });

  it('clamps above 100 percent', async () => {
    const saved: UpdateSettingsPayload[] = [];
    render(<Harness onSave={(p) => saved.push(p)} />);
    await userEvent.click(screen.getByRole('button', { name: 'LLM tunables' }));
    await userEvent.clear(input());
    await userEvent.type(input(), '150');
    await userEvent.click(screen.getByRole('button', { name: 'Save LLM tunables' }));
    expect(saved).toEqual([{ adDetectionMaxFailedWindowRatio: 1 }]);
  });
});

describe('StageTunablesSection: Do not send temperature toggle', () => {
  it('renders off by default', () => {
    render(<Harness />);
    const toggle = screen.getByRole('switch', { name: 'Do not send temperature' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
  });

  it('reflects an initial value of true', () => {
    render(<Harness omitTemperature />);
    const toggle = screen.getByRole('switch', { name: 'Do not send temperature' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
  });

  it('sends { omitTemperature: true } after switching on and saving', async () => {
    let saved: UpdateSettingsPayload | null = null;
    render(<Harness onSave={(payload) => { saved = payload; }} />);
    const user = userEvent.setup();

    await user.click(screen.getByRole('switch', { name: 'Do not send temperature' }));
    await user.click(screen.getByRole('button', { name: 'Save LLM tunables' }));

    expect(saved).toEqual({ omitTemperature: true });
  });

  it('disables every per-stage temperature input while the toggle is on', () => {
    const { container } = render(<Harness omitTemperature />);
    const numberInputs = Array.from(
      container.querySelectorAll('input[type="number"]'),
    ) as HTMLInputElement[];
    const temperatureInputs = numberInputs.filter((_, i) => i % 2 === 0).slice(0, 5);
    const maxTokenInputs = numberInputs.filter((_, i) => i % 2 === 1).slice(0, 5);

    expect(temperatureInputs).toHaveLength(5);
    for (const input of temperatureInputs) {
      expect(input.disabled).toBe(true);
    }
    for (const input of maxTokenInputs) {
      expect(input.disabled).toBe(false);
    }
  });

  it('leaves the per-stage temperature inputs enabled while the toggle is off', () => {
    const { container } = render(<Harness />);
    const numberInputs = Array.from(
      container.querySelectorAll('input[type="number"]'),
    ) as HTMLInputElement[];
    const temperatureInputs = numberInputs.filter((_, i) => i % 2 === 0).slice(0, 5);

    expect(temperatureInputs).toHaveLength(5);
    for (const input of temperatureInputs) {
      expect(input.disabled).toBe(false);
    }
  });
});

// Each stage block renders its own bordered card headed by an <h4>; scoping
// assertions to that card (rather than the whole page) is what lets these
// tests tell one stage's control apart from another's.
function stageCard(label: string) {
  return screen.getByRole('heading', { name: label, level: 4 }).closest('[class*="bg-muted/40"]') as HTMLElement;
}

describe('StageTunablesSection: detection window', () => {
  it('accepts a window size of 10800 seconds', () => {
    render(<Harness />);
    const card = stageCard('Detection window');
    const [sizeInput] = Array.from(
      card.querySelectorAll('input[type="number"]'),
    ) as HTMLInputElement[];
    expect(sizeInput.max).toBe('10800');
  });
});

describe('StageTunablesSection: per-stage effective provider', () => {
  it.each([false, true])('keeps chat reviewer controls editable with a native pass in either position (%s)', (nativeFirst) => {
    const native = { provider: 'typesafe', model: 'jev-latest' };
    const chat = { provider: 'anthropic', model: 'claude-sonnet' };
    render(<Harness reviewRoutes={nativeFirst ? [native, chat] : [chat, native]} />);
    const reviewer = stageCard('Reviewer (pass 1 and pass 2)');
    expect(screen.queryByText(/experimental/i)).toBeNull();
    expect(within(reviewer).getByText('Reasoning budget (legacy Anthropic models)')).toBeDefined();
    for (const input of reviewer.querySelectorAll('input:not([id$="Temperature"]),select')) {
      expect((input as HTMLInputElement).disabled).toBe(false);
    }
    expect(within(reviewer).queryByText('Chat settings do not apply to System One.')).toBeNull();
  });

  it('disables shared reviewer chat controls only when both review routes are native', () => {
    render(<Harness reviewRoutes={[
      { provider: 'typesafe', model: 'jev-latest' },
      { provider: 'systemone-compatible', model: 'custom-native-model' },
    ]} />);
    const reviewer = stageCard('Reviewer (pass 1 and pass 2)');
    for (const input of reviewer.querySelectorAll('input,select')) {
      expect((input as HTMLInputElement).disabled).toBe(true);
    }
  });
  it('shows the Anthropic control for a stage on the global provider and the generic control for one routed elsewhere', () => {
    render(<Harness llmProvider="anthropic" verificationProvider="ollama" />);

    const detection = stageCard('Ad detection (pass 1)');
    expect(within(detection).getByText('Reasoning budget (legacy Anthropic models)')).toBeDefined();
    expect(within(detection).getByText('Reasoning effort (adaptive Anthropic models)')).toBeDefined();

    const verification = stageCard('Verification (ad detection pass 2)');
    expect(within(verification).getByText('Reasoning effort')).toBeDefined();
    expect(within(verification).queryByText('Reasoning budget (legacy Anthropic models)')).toBeNull();
  });

  it('disables temperature and explains why for a stage on Anthropic only', () => {
    render(<Harness llmProvider="anthropic" verificationProvider="ollama" />);

    const detection = stageCard('Ad detection (pass 1)');
    const anthropicHelp = 'Not sent: the Anthropic API does not accept temperature.';
    expect(within(detection).getByText(anthropicHelp)).toBeDefined();
    expect((within(detection).getByLabelText('Temperature') as HTMLInputElement).disabled).toBe(true);

    const verification = stageCard('Verification (ad detection pass 2)');
    expect(within(verification).queryByText(anthropicHelp)).toBeNull();
    expect((within(verification).getByLabelText('Temperature') as HTMLInputElement).disabled).toBe(false);
  });

  it('saves adaptive reasoning effort for an Anthropic stage', async () => {
    let saved: UpdateSettingsPayload | null = null;
    render(<Harness llmProvider="anthropic" onSave={(payload) => { saved = payload; }} />);
    const detection = stageCard('Ad detection (pass 1)');
    const user = userEvent.setup();

    await user.selectOptions(within(detection).getByRole('combobox'), 'high');
    await user.click(screen.getByRole('button', { name: 'Save LLM tunables' }));

    expect(saved).toMatchObject({ detectionReasoningLevel: 'high' });
  });

  it('routing verification to another provider does not change the chapters or detection blocks', () => {
    render(<Harness llmProvider="anthropic" verificationProvider="ollama" />);

    expect(within(stageCard('Ad detection (pass 1)')).getByText('Reasoning budget (legacy Anthropic models)')).toBeDefined();
    expect(within(stageCard('Chapter title generation')).getByText('Reasoning budget (legacy Anthropic models)')).toBeDefined();
    expect(within(stageCard('Chapter boundary detection')).getByText('Reasoning budget (legacy Anthropic models)')).toBeDefined();
  });

  it('routes chapters to its own override independently of verification', () => {
    render(<Harness llmProvider="anthropic" verificationProvider="ollama" chaptersProvider="openrouter" />);

    // openrouter is non-Anthropic, same generic control as ollama, but the
    // point is chapters picked up its OWN override, not verification's.
    expect(within(stageCard('Chapter title generation')).getByText('Reasoning effort')).toBeDefined();
    expect(within(stageCard('Verification (ad detection pass 2)')).getByText('Reasoning effort')).toBeDefined();
    expect(within(stageCard('Ad detection (pass 1)')).getByText('Reasoning budget (legacy Anthropic models)')).toBeDefined();
  });
});

describe('StageTunablesSection: LLM provider None', () => {
  it('disables the tunables and their save button with the reason', () => {
    render(<Harness llmEnabled={false} />);
    expectGatedByLlm(screen.getByRole('button', { name: 'Save LLM tunables' }));
    expectGatedByLlm(screen.getAllByRole('spinbutton')[0]);
  });

  it('is enabled when the provider is set', () => {
    render(<Harness />);
    expectNotGatedByLlm(screen.getByRole('button', { name: 'Save LLM tunables' }));
  });
});

describe('StageTunablesSection: unsaved changes under None', () => {
  it('stops reporting a draft as unsaved once the section is disabled', async () => {
    const view = render(<Harness />);
    await userEvent.setup().click(screen.getByRole('switch', { name: 'Do not send temperature' }));
    expect(hasUnsavedChanges()).toBe(true);
    view.rerender(<Harness llmEnabled={false} />);
    expect(hasUnsavedChanges()).toBe(false);
  });
});
