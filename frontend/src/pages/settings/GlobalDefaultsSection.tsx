import CollapsibleSection from '../../components/CollapsibleSection';
import { LOW_AD_YIELD_ACTION_LABELS } from '../../utils/lowAdYield';
import type { EpisodeLogLevel, LowAdYieldAction, ReprocessCorrectionsPolicy } from '../../api/types';
import { AUTO_PROCESS_WINDOW, FEED_ADD_BACKFILL } from '../../api/types';
import NumberInput, { parseInteger } from '../../components/NumberInput';
import ToggleSwitch from '../../components/ToggleSwitch';
import PodpingServersSection from './PodpingServersSection';
import { selectBase, labelBase } from '../../components/fieldStyles';

interface GlobalDefaultsSectionProps {
  autoProcessEnabled: boolean;
  onAutoProcessEnabledChange: (enabled: boolean) => void;
  autoProcessMaxAgeHours: number;
  onAutoProcessMaxAgeHoursChange: (hours: number) => void;
  feedAddBackfillCount: number;
  onFeedAddBackfillCountChange: (count: number) => void;
  dormantFeedDays: number;
  onDormantFeedDaysChange: (days: number) => void;
  rssRefreshIntervalMinutes: number;
  onRssRefreshIntervalMinutesChange: (value: number) => void;
  adaptiveRefreshEnabled: boolean;
  onAdaptiveRefreshEnabledChange: (enabled: boolean) => void;
  adaptiveRefreshMaxMinutes: number;
  onAdaptiveRefreshMaxMinutesChange: (value: number) => void;
  podpingEnabled: boolean;
  onPodpingEnabledChange: (enabled: boolean) => void;
  maxFeedEpisodes: number;
  onMaxFeedEpisodesChange: (n: number) => void;
  onlyExposeProcessedDefault: boolean;
  onOnlyExposeProcessedDefaultChange: (enabled: boolean) => void;
  feedItunesBlock: boolean;
  onFeedItunesBlockChange: (enabled: boolean) => void;
  requireManualApprovalDefault: boolean;
  onRequireManualApprovalDefaultChange: (enabled: boolean) => void;
  preciseCutEdges: boolean;
  onPreciseCutEdgesChange: (enabled: boolean) => void;
  cutEdgePauseDropDb: number;
  onCutEdgePauseDropDbChange: (value: number) => void;
  cutEdgeCrossfadeMs: number;
  onCutEdgeCrossfadeMsChange: (value: number) => void;
  heldWidenSeconds: number;
  onHeldWidenSecondsChange: (value: number) => void;
  lowAdYieldAction: LowAdYieldAction;
  onLowAdYieldActionChange: (action: LowAdYieldAction) => void;
  reprocessCorrectionsPolicy?: ReprocessCorrectionsPolicy;
  onReprocessCorrectionsPolicyChange?: (policy: ReprocessCorrectionsPolicy) => void;
  episodeLogRetentionDays: number;
  onEpisodeLogRetentionDaysChange: (days: number) => void;
  episodeLogLevel: EpisodeLogLevel;
  onEpisodeLogLevelChange: (level: EpisodeLogLevel) => void;
  textRecurrenceHints: boolean;
  onTextRecurrenceHintsChange: (enabled: boolean) => void;
  differentialFetchMode: 'auto' | 'on' | 'off';
  onDifferentialFetchModeChange: (mode: 'auto' | 'on' | 'off') => void;
}

function GlobalDefaultsSection({
  autoProcessEnabled,
  onAutoProcessEnabledChange,
  autoProcessMaxAgeHours,
  onAutoProcessMaxAgeHoursChange,
  feedAddBackfillCount,
  onFeedAddBackfillCountChange,
  dormantFeedDays,
  onDormantFeedDaysChange,
  rssRefreshIntervalMinutes,
  onRssRefreshIntervalMinutesChange,
  adaptiveRefreshEnabled,
  onAdaptiveRefreshEnabledChange,
  adaptiveRefreshMaxMinutes,
  onAdaptiveRefreshMaxMinutesChange,
  podpingEnabled,
  onPodpingEnabledChange,
  maxFeedEpisodes,
  onMaxFeedEpisodesChange,
  onlyExposeProcessedDefault,
  feedItunesBlock,
  onFeedItunesBlockChange,
  onOnlyExposeProcessedDefaultChange,
  requireManualApprovalDefault,
  onRequireManualApprovalDefaultChange,
  preciseCutEdges,
  onPreciseCutEdgesChange,
  cutEdgePauseDropDb,
  onCutEdgePauseDropDbChange,
  cutEdgeCrossfadeMs,
  onCutEdgeCrossfadeMsChange,
  heldWidenSeconds,
  onHeldWidenSecondsChange,
  lowAdYieldAction,
  onLowAdYieldActionChange,
  reprocessCorrectionsPolicy = 'keep',
  onReprocessCorrectionsPolicyChange = () => {},
  episodeLogRetentionDays,
  onEpisodeLogRetentionDaysChange,
  episodeLogLevel,
  onEpisodeLogLevelChange,
  textRecurrenceHints,
  onTextRecurrenceHintsChange,
  differentialFetchMode,
  onDifferentialFetchModeChange,
}: GlobalDefaultsSectionProps) {
  return (
    <CollapsibleSection
      title="Global defaults"
      subtitle="Applied to every feed unless overridden on the feed's own settings."
    >
      <div className="space-y-6">
        <div>
          <label htmlFor="differentialFetchMode" className={labelBase}>
            Cross-fetch differential default
          </label>
          <select id="differentialFetchMode" value={differentialFetchMode}
            onChange={(e) => onDifferentialFetchModeChange(e.target.value as 'auto' | 'on' | 'off')}
            className={`w-full ${selectBase}`}
            aria-describedby="differentialFetchMode-help">
            <option value="auto">Auto for dynamic-ad feeds</option>
            <option value="on">On for every subscribed feed</option>
            <option value="off">Off</option>
          </select>
          <p id="differentialFetchMode-help" className="mt-2 text-sm text-muted-foreground">Feeds can inherit this default or choose their own mode.</p>
        </div>
        {/* Auto-process new episodes */}
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={autoProcessEnabled}
              onChange={onAutoProcessEnabledChange}
              ariaLabel="Auto-process new episodes"
            />
            <span className="text-sm font-medium text-foreground">
              Auto-process new episodes
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Queues each newly discovered episode for processing. Per-feed Auto-Process can override this.
          </p>
        </div>

        {/* Auto-process window */}
        <div className="pt-4 border-t border-border">
          <label htmlFor="autoProcessMaxAgeHours" className={labelBase}>
            Auto-process episodes published within
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="autoProcessMaxAgeHours"
              value={autoProcessMaxAgeHours}
              min={AUTO_PROCESS_WINDOW.min}
              max={AUTO_PROCESS_WINDOW.max}
              step={1}
              fallback={AUTO_PROCESS_WINDOW.default}
              parse={parseInteger}
              ariaDescribedBy="autoProcessMaxAgeHours-help"
              onCommit={onAutoProcessMaxAgeHoursChange}
            />
            <span className="text-sm text-muted-foreground">hours ({AUTO_PROCESS_WINDOW.min} to {AUTO_PROCESS_WINDOW.max})</span>
          </div>
          <p id="autoProcessMaxAgeHours-help" className="mt-2 text-sm text-muted-foreground">
            Newly discovered episodes older than this wait until you process them. Set it longer than the gap between runs.
          </p>
        </div>

        {/* Backfill on add */}
        <div className="pt-4 border-t border-border">
          <label htmlFor="feedAddBackfillCount" className={labelBase}>
            Episodes to process when a feed is added
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="feedAddBackfillCount"
              value={feedAddBackfillCount}
              min={FEED_ADD_BACKFILL.min}
              max={FEED_ADD_BACKFILL.max}
              step={1}
              fallback={FEED_ADD_BACKFILL.default}
              parse={parseInteger}
              ariaDescribedBy="feedAddBackfillCount-help"
              onCommit={onFeedAddBackfillCountChange}
            />
            <span className="text-sm text-muted-foreground">episodes ({FEED_ADD_BACKFILL.min} to {FEED_ADD_BACKFILL.max})</span>
          </div>
          <p id="feedAddBackfillCount-help" className="mt-2 text-sm text-muted-foreground">
            The newest episodes are processed regardless of age. 0 turns it off.
          </p>
        </div>

        {/* Dormant feeds */}
        <div className="pt-4 border-t border-border">
          <label htmlFor="dormantFeedDays" className={labelBase}>
            Pause auto-process for unrequested feeds
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="dormantFeedDays"
              value={dormantFeedDays}
              min={0}
              max={3650}
              step={1}
              fallback={0}
              onCommit={onDormantFeedDaysChange}
            />
            <span className="text-sm text-muted-foreground">days, 0 to turn off</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            A feed no app has fetched for this many days is dormant and pauses auto-processing until its next fetch. Feeds set to Enabled are exempt.
          </p>
        </div>

        {/* Feed refresh interval */}
        <div className="pt-4 border-t border-border">
          <label htmlFor="rssRefreshIntervalMinutes" className={labelBase}>
            Feed refresh interval
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="rssRefreshIntervalMinutes"
              value={rssRefreshIntervalMinutes}
              min={5}
              max={1440}
              step={1}
              fallback={15}
              onCommit={onRssRefreshIntervalMinutesChange}
            />
            <span className="text-sm text-muted-foreground">5 to 1440</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            The shortest wait, in minutes, between checks of a feed. Default 15.
          </p>
          <label className="mt-4 flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={adaptiveRefreshEnabled}
              onChange={onAdaptiveRefreshEnabledChange}
              ariaLabel="Adapt refresh to each feed"
            />
            <span className="text-sm font-medium text-foreground">Adapt refresh to each feed</span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Adaptive refresh checks busy feeds often and quiet feeds less often, and backs off when a host is failing or asks to wait. When off, every feed uses the interval above; host wait requests and failure backoff still apply.
          </p>
          {adaptiveRefreshEnabled && (
            <div className="mt-3">
              <label htmlFor="adaptiveRefreshMaxMinutes" className={labelBase}>
                Longest wait for a healthy feed
              </label>
              <div className="flex items-center gap-3">
                <NumberInput
                  id="adaptiveRefreshMaxMinutes"
                  value={adaptiveRefreshMaxMinutes}
                  min={rssRefreshIntervalMinutes}
                  max={1440}
                  step={1}
                  fallback={60}
                  onCommit={onAdaptiveRefreshMaxMinutesChange}
                />
                <span className="text-sm text-muted-foreground">minutes, at least the interval above</span>
              </div>
            </div>
          )}
        </div>

        {/* Podping notifications */}
        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={podpingEnabled}
              onChange={onPodpingEnabledChange}
              ariaLabel="Podping notifications"
            />
            <span className="text-sm font-medium text-foreground">
              Podping notifications
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Refresh when a supported host announces an episode. Regular refreshes still run.
          </p>
          <div hidden={!podpingEnabled}>
            <CollapsibleSection
              title="Podping servers"
              defaultOpen
              variant="subsection"
            >
              <PodpingServersSection enabled={podpingEnabled} />
            </CollapsibleSection>
          </div>
        </div>

        {/* Max feed episodes */}
        <div className="pt-4 border-t border-border">
          <label
            htmlFor="maxFeedEpisodesGlobal"
            className="block text-sm font-medium text-foreground mb-2"
          >
            Max episodes per served feed
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="maxFeedEpisodesGlobal"
              value={maxFeedEpisodes}
              min={10}
              max={500}
              fallback={10}
              parse={(s) => parseInt(s, 10)}
              onCommit={onMaxFeedEpisodesChange}
            />
            <span className="text-sm text-muted-foreground">episodes (10-500)</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            Caps how many recent episodes appear in each served RSS feed. Per-feed Max Episodes can override this.
          </p>
        </div>

        {/* Low ad yield response */}
        <div className="pt-4 border-t border-border">
          <label htmlFor="lowAdYieldAction" className={labelBase}>
            When an episode detects fewer ads than usual
          </label>
          <select
            id="lowAdYieldAction"
            value={lowAdYieldAction}
            onChange={(e) => onLowAdYieldActionChange(e.target.value as LowAdYieldAction)}
            className={`w-full ${selectBase}`}
            aria-describedby="lowAdYieldAction-help"
          >
            {(Object.keys(LOW_AD_YIELD_ACTION_LABELS) as LowAdYieldAction[]).map((action) => (
              <option key={action} value={action}>{LOW_AD_YIELD_ACTION_LABELS[action]}</option>
            ))}
          </select>
          <p id="lowAdYieldAction-help" className="mt-2 text-sm text-muted-foreground">
            When an episode finishes with far less ad time removed than its feed usually yields, runs this action once per episode.
          </p>
        </div>

        {/* Episode corrections on reprocess */}
        <div className="pt-4 border-t border-border">
          <label htmlFor="reprocessCorrectionsPolicy" className={labelBase}>
            Episode corrections on reprocess
          </label>
          <select
            id="reprocessCorrectionsPolicy"
            value={reprocessCorrectionsPolicy}
            onChange={(e) => onReprocessCorrectionsPolicyChange(e.target.value as ReprocessCorrectionsPolicy)}
            className={`w-full ${selectBase}`}
            aria-describedby="reprocessCorrectionsPolicy-help"
          >
            <option value="keep">Keep corrections</option>
            <option value="delete">Discard corrections</option>
            <option value="auto">Discard if original is kept</option>
          </select>
          <p id="reprocessCorrectionsPolicy-help" className="mt-2 text-sm text-muted-foreground">
            This applies when you start Reprocess, Full reprocess, or Re-detect ads on an episode. Discarding removes the episode&apos;s confirmations, trims, rejections, and manual ads before detection runs. The third choice discards corrections only if the original audio is retained. Discarded rejections no longer suppress similar text in the feed&apos;s other episodes. Automatic reruns and Recut audio always keep corrections, and patterns are not deleted.
          </p>
        </div>

        {/* Episode run logs */}
        <div className="pt-4 border-t border-border">
          <label
            htmlFor="episodeLogRetentionDays"
            className="block text-sm font-medium text-foreground mb-2"
          >
            Keep episode run logs for
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="episodeLogRetentionDays"
              value={episodeLogRetentionDays}
              min={0}
              max={365}
              fallback={30}
              parse={(s) => parseInt(s, 10)}
              onCommit={onEpisodeLogRetentionDaysChange}
            />
            <span className="text-sm text-muted-foreground">days (0-365)</span>
          </div>
          <p id="episodeLogLevel-help" className="mt-2 text-sm text-muted-foreground">
            Keeps each run's pipeline log, shown on the episode page, for this many days. 0 keeps nothing and deletes stored logs.
          </p>
          <label
            htmlFor="episodeLogLevel"
            className="block text-sm font-medium text-foreground mt-4 mb-2"
          >
            Detail kept in a run log
          </label>
          <select
            id="episodeLogLevel"
            value={episodeLogLevel}
            onChange={(e) => onEpisodeLogLevelChange(e.target.value as EpisodeLogLevel)}
            className={`w-full ${selectBase}`}
            aria-describedby={["episodeLogLevel" + '-help', "episodeLogLevel" + '-help-2'].join(' ')}
          >
            <option value="debug">Everything the pipeline logs</option>
            <option value="info">Info and above</option>
          </select>
          <p id="episodeLogLevel-help-2" className="mt-2 text-sm text-muted-foreground">
            Run logs keep only what the server logs, so debug lines need LOG_LEVEL set to debug too.
          </p>
        </div>

        {/* Only expose processed episodes */}
        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={onlyExposeProcessedDefault}
              onChange={onOnlyExposeProcessedDefaultChange}
              ariaLabel="Only expose processed episodes in feed"
            />
            <span className="text-sm font-medium text-foreground">
              Only expose processed episodes in feed
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Hides unprocessed episodes from served RSS feeds so podcast apps don't auto-download one that would return a 503. Each feed can override this.
          </p>
        </div>

        {/* Mark served feeds private */}
        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={feedItunesBlock}
              onChange={onFeedItunesBlockChange}
              ariaLabel="Mark served feeds private"
            />
            <span className="text-sm font-medium text-foreground">
              Mark served feeds private
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Adds itunes:block so directories skip your feeds and Pocket Casts stops matching the public show. Feeds already matched must be re-added.
          </p>
        </div>

        {/* Require manual approval */}
        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={requireManualApprovalDefault}
              onChange={onRequireManualApprovalDefaultChange}
              ariaLabel="Require manual approval"
            />
            <span className="text-sm font-medium text-foreground">
              Require manual approval
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Processed episodes stay out of the served feed until approved on the episode page or the Queue's Episode review tab. A recut approves the episode.
          </p>
        </div>

        {/* Precise cut edges */}
        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={preciseCutEdges}
              onChange={onPreciseCutEdgesChange}
              ariaLabel="Precise cut edges"
            />
            <span className="text-sm font-medium text-foreground">
              Precise cut edges
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Moves each cut edge up to 1.5 s into the nearest pause, so no cut splits a word.
          </p>
          {preciseCutEdges && (
            <div className="mt-4 space-y-4">
              <div>
                <label htmlFor="cutEdgePauseDropDb" className={labelBase}>
                  Pause drop below speech (dB)
                </label>
                <div className="flex items-center gap-3">
                  <NumberInput
                    id="cutEdgePauseDropDb"
                    value={cutEdgePauseDropDb}
                    min={6}
                    max={40}
                    step={0.5}
                    fallback={15}
                    ariaDescribedBy="cutEdgePauseDropDb-help"
                    onCommit={onCutEdgePauseDropDbChange}
                  />
                  <span className="text-sm text-muted-foreground">dB (6 to 40)</span>
                </div>
                <p id="cutEdgePauseDropDb-help" className="mt-2 text-sm text-muted-foreground">
                  How many dB below the surrounding speech a pause next to a cut edge must sit (default 15).
                </p>
              </div>
              <div>
                <label htmlFor="cutEdgeCrossfadeMs" className={labelBase}>
                  Cut edge crossfade (ms)
                </label>
                <div className="flex items-center gap-3">
                  <NumberInput
                    id="cutEdgeCrossfadeMs"
                    value={cutEdgeCrossfadeMs}
                    min={0}
                    max={200}
                    step={5}
                    fallback={40}
                    ariaDescribedBy="cutEdgeCrossfadeMs-help"
                    onCommit={onCutEdgeCrossfadeMsChange}
                  />
                  <span className="text-sm text-muted-foreground">ms (0 to 200)</span>
                </div>
                <p id="cutEdgeCrossfadeMs-help" className="mt-2 text-sm text-muted-foreground">
                  Equal-power crossfade length where kept audio meets kept audio without a replacement clip (0 keeps plain cuts, default 40).
                </p>
              </div>
            </div>
          )}
        </div>

        {/* Widen held ads */}
        <div className="pt-4 border-t border-border">
          <label htmlFor="heldWidenSeconds" className={labelBase}>
            Widen held ads by (seconds)
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="heldWidenSeconds"
              value={heldWidenSeconds}
              min={0}
              max={120}
              step={1}
              fallback={0}
              ariaDescribedBy="heldWidenSeconds-help"
              onCommit={onHeldWidenSecondsChange}
            />
            <span className="text-sm text-muted-foreground">seconds (0 to 120)</span>
          </div>
          <p id="heldWidenSeconds-help" className="mt-2 text-sm text-muted-foreground">
            How far a held ad's edges can move outside the reviewed span (0 keeps them within 0.5 s). Above 0, Adjust approves the ad at once.
          </p>
        </div>

        {/* Text recurrence hints */}
        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={textRecurrenceHints}
              onChange={onTextRecurrenceHintsChange}
              ariaLabel="Text recurrence hints"
            />
            <span className="text-sm font-medium text-foreground">
              Text recurrence hints
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Experimental detection hints from repeated wording. Text matches alone never cut audio.
          </p>
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default GlobalDefaultsSection;
