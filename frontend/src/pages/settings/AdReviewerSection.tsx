import CollapsibleSection from '../../components/CollapsibleSection';
import ConfirmResetButton from './ConfirmResetButton';
import ToggleSwitch from '../../components/ToggleSwitch';
import PromptField from './PromptField';
import NumberInput from '../../components/NumberInput';
import { Link } from 'react-router';
import { labelBase, focusRing } from '../../components/fieldStyles';
import { touchTarget } from '../../components/buttonStyles';
import { LlmGate } from './LlmGate';
import { useLlmEnabled } from '../../hooks/useLlmEnabled';
import { InfoNotice, REVIEWER_DOCS_URL } from '../../components/InfoNotice';

export interface ReviewerState {
  enabled: boolean;
  // 'same_as_pass' inherits both provider and model from whichever pass is
  // being reviewed; reviewModel is only consulted when this is explicit.
  provider: string;
  model: string;
  maxShift: number;
  reviewPrompt: string;
  resurrectPrompt: string;
  reviewPromptOverride: string;
  resurrectPromptOverride: string;
  parallelAds: number;
  updatePatterns: boolean;
  minTrimThreshold: number;
}

interface AdReviewerSectionProps {
  reviewer: ReviewerState;
  onChange: (next: ReviewerState) => void;
  onResetPrompts: () => void;
  resetIsPending: boolean;
  // Resolved provider and model the reviewer runs on, chosen under AI models.
  runsOn: string;
  // Per-prompt reset (issue #626); the override fields have no button of
  // their own since resetting the base prompt clears its override too.
  reviewPromptIsDefault?: boolean;
  // The API says the review stage resolves to System One, so the reviewer cannot run.
  needsLlm?: boolean;
  // An LLM is configured on a route the reviewer can run on; the Recommended notice needs it.
  reviewerCanRun?: boolean;
  resurrectPromptIsDefault?: boolean;
  onResetReviewPrompt?: () => void;
  onResetResurrectPrompt?: () => void;
}

function AdReviewerSection({
  reviewer,
  onChange,
  onResetPrompts,
  resetIsPending,
  runsOn,
  reviewPromptIsDefault,
  needsLlm = false,
  reviewerCanRun = false,
  resurrectPromptIsDefault,
  onResetReviewPrompt,
  onResetResurrectPrompt,
}: AdReviewerSectionProps) {
  const llmEnabled = useLlmEnabled();
  const recommend = reviewerCanRun && !reviewer.enabled && !needsLlm;
  const update = <K extends keyof ReviewerState>(key: K, value: ReviewerState[K]) =>
    onChange({ ...reviewer, [key]: value });

  return (
    <CollapsibleSection
      title="Ad reviewer"
      subtitle="Reviews each detected ad and decides confirm, adjust, or reject before the cut. On by default for new installs."
      anchorId="ad-reviewer"
    >
      <LlmGate
        disabled={!llmEnabled}
        id="ad-reviewer"
        className="space-y-6 max-sm:[&_input]:min-h-11 max-sm:[&_select]:min-h-11 max-sm:[&_button]:min-h-11"
      >
        {recommend && (
          <InfoNotice testId="ad-reviewer-recommended" docsHref={REVIEWER_DOCS_URL} docsLabel="About the ad reviewer">
            <strong className="font-medium">Recommended.</strong> Turn on the ad reviewer. It checks each proposed cut once and fixes boundaries, and works best on a more capable model than detection.
          </InfoNotice>
        )}
        {reviewer.enabled && needsLlm && (
          <InfoNotice testId="ad-reviewer-needs-llm">
            The reviewer is on but does not run while detection uses System One, which cannot review. Pick a chat provider under AI models to use it.
          </InfoNotice>
        )}
        {/* Reviewer behavior */}
        <div className="space-y-6">
          <div>
            <label className="flex items-center gap-3 cursor-pointer">
              <ToggleSwitch
                checked={reviewer.enabled}
                onChange={(v) => update('enabled', v)}
                ariaLabel="Enable ad reviewer"
              />
              <span className="text-sm font-medium text-foreground">
                Enable ad reviewer
              </span>
            </label>
            <p className="mt-2 text-sm text-muted-foreground ml-14">
              Adds one LLM call per detected ad. Worth it on comedy, fiction, and sponsor-adjacent news podcasts where the detector struggles with editorial mentions.
            </p>
          </div>

          <p className="text-sm text-muted-foreground" data-testid="ad-reviewer-runs-on">
            Runs on: <span className="text-foreground">{runsOn}</span>.{' '}
            <Link to="#ai-models" className={`${touchTarget} text-primary hover:underline ${focusRing}`}>Change in AI models</Link>
          </p>

          <div>
            <label htmlFor="reviewMaxBoundaryShift" className={labelBase}>
              Max boundary shift
            </label>
            <div className="flex items-center gap-3">
              {/* Clamp on edit so an empty or out-of-range value never reaches Save (the backend rejects them). */}
              <NumberInput
                id="reviewMaxBoundaryShift"
                value={reviewer.maxShift}
                min={1}
                max={600}
                fallback={60}
                parse={(s) => parseInt(s, 10)}
                onCommit={(v) => update('maxShift', v)}
              />
              <span className="text-sm text-muted-foreground">seconds (1-600)</span>
            </div>
            <p className="mt-2 text-sm text-muted-foreground">
              Cap on how far the reviewer can move boundaries when it chooses adjust. Enforced in code, not just the prompt.
            </p>
          </div>

          <div>
            <label htmlFor="reviewerParallelAds" className={labelBase}>
              Parallel ad reviews
            </label>
            <div className="flex items-center gap-3">
              <NumberInput
                id="reviewerParallelAds"
                value={reviewer.parallelAds}
                min={1}
                max={32}
                step={1}
                fallback={4}
                parse={(s) => parseInt(s, 10)}
                onCommit={(v) => update('parallelAds', v)}
              />
              <span className="text-sm text-muted-foreground">ads at a time (1-32)</span>
            </div>
            <p className="mt-2 text-sm text-muted-foreground">
              Higher values increase provider load.
            </p>
          </div>
        </div>

        {/* Pattern learning */}
        <div className="pt-6 border-t border-border space-y-4">
          <div>
            <label className="flex items-center gap-3 cursor-pointer">
              <ToggleSwitch
                checked={reviewer.updatePatterns}
                onChange={(v) => update('updatePatterns', v)}
                ariaLabel={reviewer.updatePatterns ? 'Pattern updates enabled' : 'Pattern updates disabled'}
              />
              <span className="text-sm font-medium text-foreground">
                Update patterns from reviewer adjustments
              </span>
            </label>
            <p className="mt-2 text-sm text-muted-foreground ml-14">
              When a reviewer trims an ad's boundaries by more than the threshold, the matching local pattern's text is re-extracted from the new bounds. AdSieve patterns are never rewritten automatically.
            </p>
          </div>

          {reviewer.updatePatterns && (
            <div>
              <label htmlFor="minTrimThreshold" className={labelBase}>
                Minimum trim threshold
              </label>
              <div className="flex items-center gap-3">
                <NumberInput
                  id="minTrimThreshold"
                  value={reviewer.minTrimThreshold}
                  min={1}
                  max={120}
                  fallback={20}
                  onCommit={(v) => update('minTrimThreshold', v)}
                />
                <span className="text-sm text-muted-foreground">seconds (1-120)</span>
              </div>
              <p className="mt-2 text-sm text-muted-foreground">
                Re-extract a pattern only when the reviewer trims at least this much off an ad. Smaller edits leave the saved pattern alone.
              </p>
            </div>
          )}
        </div>

        {/* Prompts */}
        <div className="pt-6 border-t border-border space-y-6">
          <PromptField
            id="reviewPrompt"
            label="Review prompt (confirm / adjust / reject)"
            value={reviewer.reviewPrompt}
            onChange={(v) => update('reviewPrompt', v)}
            helpText={
              <>
                Placeholders: <code>{'{sponsor_database}'}</code>, <code>{'{max_boundary_shift_seconds}'}</code>. Remove a placeholder to skip that injection.
              </>
            }
            onReset={onResetReviewPrompt}
            isDefault={reviewPromptIsDefault}
          />
          <PromptField
            id="reviewPromptOverride"
            label="Review override"
            value={reviewer.reviewPromptOverride}
            onChange={(v) => update('reviewPromptOverride', v)}
            rows={3}
            helpText={
              <>
                Optional. Appended to the review prompt at run time. Put <code>{'{override}'}</code> in a customized prompt above to change where it goes.
              </>
            }
          />

          <PromptField
            id="resurrectPrompt"
            label="Resurrect prompt (resurrect / reject)"
            value={reviewer.resurrectPrompt}
            onChange={(v) => update('resurrectPrompt', v)}
            helpText={
              <>
                Second-guesses validator rejections in the resurrection band. Placeholder: <code>{'{sponsor_database}'}</code>.
              </>
            }
            onReset={onResetResurrectPrompt}
            isDefault={resurrectPromptIsDefault}
          />
          <PromptField
            id="resurrectPromptOverride"
            label="Resurrect override"
            value={reviewer.resurrectPromptOverride}
            onChange={(v) => update('resurrectPromptOverride', v)}
            rows={3}
            helpText={
              <>
                Optional. Appended to the resurrect prompt at run time. Put <code>{'{override}'}</code> in a customized prompt above to change where it goes.
              </>
            }
          />

          <ConfirmResetButton
            label="Reset reviewer prompts to default"
            isPending={resetIsPending}
            onConfirm={onResetPrompts}
          />
        </div>
      </LlmGate>
    </CollapsibleSection>
  );
}

export default AdReviewerSection;
