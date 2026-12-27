import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import type { AdPattern, BundlePreview, PatternOverride, PatternOverrides } from '../api/patterns';
import {
  TIER_LABEL, isAdSievePattern, isEditedAdSieve, isSponsorBlockPattern, previewExportBundle,
} from '../api/patterns';
import { startCommunitySync } from '../api/community';
import { useCommunitySyncStatus } from '../hooks/useCommunitySyncStatus';
import { useReviewRefresh } from '../hooks/useReviewRefresh';
import { PatternExportEditRow } from './PatternExportEditRow';
import { AdSieveReviewStep } from './AdSieveReviewStep';
import { getErrorMessage } from '../api/client';
import { useDraftClose } from '../hooks/useDraftClose';
import { Modal, dialogFooterBtn } from './Modal';
import CloseButton from './CloseButton';
import Checkbox from './Checkbox';
import { focusRing } from './fieldStyles';
import { btnBase, btnOutline, btnPrimary } from './buttonStyles';
import { apiUrl } from '../urlPrefix';
import { DemoDisabled } from './DemoDisabled';
import { Badge } from './Badge';
import { ScopeBadge } from './ScopeBadge';
import { PatternSourceBadge } from './PatternSourceBadge';
import { patternSubjectName } from '../utils/segmentCategory';

interface Props {
  open: boolean;
  patterns: AdPattern[];
  onClose: () => void;
  // Opens a pattern in its detail dialog, for the link to an original in the review step.
  onOpenPattern?: (pattern: AdPattern) => void;
  // The Patterns header Share button opens on Check readiness and runs it for the default selection.
  initialDestination?: Destination;
  checkOnOpen?: boolean;
}

type Destination = 'download' | 'community';
type Phase = 'select' | 'updating' | 'review';

type ReadyGroups = { clean: boolean; warned: boolean };

// Ready ids split by whether the check attached a warning.
function readyGroupIds(preview: BundlePreview) {
  const warnedSet = new Set(preview.warnings.map((w) => w.id));
  return {
    clean: preview.ready.filter((id) => !warnedSet.has(id)),
    warned: preview.ready.filter((id) => warnedSet.has(id)),
  };
}

const UNKNOWN_SPONSOR = '(unknown sponsor)';
const SYNC_POLL_MS = 1000;
const SYNC_WAIT_LIMIT_MS = 120 * SYNC_POLL_MS;

function PatternExportDialogImpl({ patterns, onClose, onOpenPattern, initialDestination = 'download', checkOnOpen = false }: Omit<Props, 'open'>) {
  const titleId = useId();
  const [destination, setDestination] = useState<Destination>(initialDestination);
  // Initial selection = every pattern in the current filter. The parent
  // remounts this component each open (see key= below), so useState
  // initializer runs fresh and stays in sync with the filter.
  const [selected, setSelected] = useState<Set<number>>(
    () => new Set(patterns.map((p) => p.id)),
  );
  const [includeDisabled, setIncludeDisabled] = useState(false);
  const [includeCorrections, setIncludeCorrections] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<BundlePreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [patternOverrides, setPatternOverrides] = useState<PatternOverrides>({});
  const [expandedRowId, setExpandedRowId] = useState<number | null>(null);
  const [phase, setPhase] = useState<Phase>('select');
  const [include, setInclude] = useState<ReadyGroups>({ clean: true, warned: true });
  // Ids chosen on the readiness result; the review keeps them whatever group they land in after its re-check.
  const [reviewIds, setReviewIds] = useState<number[] | null>(null);
  // Set once the catalog sync was started; the status is polled until it reports finished.
  const [syncWaitStart, setSyncWaitStart] = useState<number | null>(null);
  const sync = useCommunitySyncStatus({ refetchInterval: syncWaitStart !== null ? SYNC_POLL_MS : false });
  const contributing = sync.canContribute;

  // Own patterns, and AdSieve patterns the operator edited: those go out as variants of their original.
  const visiblePatterns = useMemo(
    () => destination === 'community'
      ? patterns.filter((p) => !isSponsorBlockPattern(p) && (!isAdSievePattern(p) || isEditedAdSieve(p)))
      : patterns,
    [patterns, destination],
  );
  const skippedSponsorBlock = destination === 'community' ? patterns.filter(isSponsorBlockPattern).length : 0;
  const hiddenAdSieve = destination === 'community' ? patterns.length - visiblePatterns.length - skippedSponsorBlock : 0;

  const effectiveSelection = useMemo(() => {
    const visibleIds = new Set(visiblePatterns.map((p) => p.id));
    return new Set(Array.from(selected).filter((id) => visibleIds.has(id)));
  }, [selected, visiblePatterns]);

  const selectedIds = useMemo(() => Array.from(effectiveSelection), [effectiveSelection]);
  const closed = useRef(false);
  const review = useReviewRefresh({
    ids: reviewIds ?? selectedIds,
    overrides: patternOverrides,
    onOverrides: setPatternOverrides,
    onPreview: (next) => { if (!closed.current) { setPreview(next); setError(null); } },
    onError: setError,
  });
  const { alive } = review;

  const allSelected = useMemo(
    () => visiblePatterns.length > 0
      && visiblePatterns.every((p) => effectiveSelection.has(p.id)),
    [visiblePatterns, effectiveSelection],
  );

  function toggleAll() {
    if (allSelected) {
      const visibleIds = new Set(visiblePatterns.map((p) => p.id));
      setSelected((prev) => new Set(Array.from(prev).filter((id) => !visibleIds.has(id))));
    } else {
      setSelected((prev) => {
        const next = new Set(prev);
        for (const p of visiblePatterns) next.add(p.id);
        return next;
      });
    }
  }

  function toggleOne(id: number) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  // Closing during the catalog update stops the wait; a late finish must not change anything.
  function handleClose() {
    closed.current = true;
    setSyncWaitStart(null);
    onClose();
  }
  const hasEdits = Object.keys(patternOverrides).length > 0;
  const closeBlocked = busy && phase !== 'updating';
  const { requestClose, confirmation } = useDraftClose(hasEdits, handleClose, closeBlocked);

  function changeDestination(d: Destination) {
    setDestination(d);
    setPreview(null);
    setError(null);
    // Overrides only apply in community mode; switching destinations
    // resets the workflow surface, including any pending edits.
    setPatternOverrides({});
    setExpandedRowId(null);
    setPhase('select');
    setReviewIds(null);
    review.reset();
  }

  function downloadSelected() {
    if (effectiveSelection.size === 0) return;
    const params = new URLSearchParams();
    params.set('ids', Array.from(effectiveSelection).join(','));
    if (includeDisabled) params.set('include_disabled', 'true');
    if (includeCorrections) params.set('include_corrections', 'true');
    const url = apiUrl(`/patterns/export?${params.toString()}`);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'minuspod-patterns.json';
    a.click();
    onClose();
  }

  function overridesForIds(ids: number[]): PatternOverrides | undefined {
    const idSet = new Set(ids);
    const scoped: PatternOverrides = {};
    for (const [k, v] of Object.entries(patternOverrides)) {
      const pid = Number(k);
      if (idSet.has(pid)) scoped[pid] = v;
    }
    return Object.keys(scoped).length > 0 ? scoped : undefined;
  }

  async function runPreview() {
    if (effectiveSelection.size === 0 || busy) return;
    setBusy(true);
    setError(null);
    try {
      const ids = Array.from(effectiveSelection);
      const result = await previewExportBundle(ids, overridesForIds(ids));
      setPreview(result);
    } catch (e) {
      setError(getErrorMessage(e, 'Could not check pattern readiness.'));
    } finally {
      setBusy(false);
    }
  }

  const runPreviewRef = useRef(runPreview);
  useEffect(() => { runPreviewRef.current = runPreview; });
  const autoChecked = useRef(false);
  useEffect(() => {
    if (!checkOnOpen || autoChecked.current) return;
    autoChecked.current = true;
    void runPreviewRef.current();
  }, [checkOnOpen]);

  async function startSubmit() {
    if (!preview || busy) return;
    const groups = readyGroupIds(preview);
    const ids = [...(include.clean ? groups.clean : []), ...(include.warned ? groups.warned : [])];
    if (ids.length === 0) return;
    setReviewIds(ids);
    setBusy(true);
    setError(null);
    setPhase('updating');
    try {
      await startCommunitySync();
    } catch {
      // A sync already running is the one to wait for; any other failure shows up in the readiness check.
    }
    if (alive.current && !closed.current) setSyncWaitStart(Date.now());
  }

  // Runs once the catalog sync has finished, failed to report, or the wait ran out.
  async function openReview() {
    if (closed.current) return;
    setSyncWaitStart(null);
    try {
      const result = await review.recheck();
      if (result === 'applied' && alive.current && !closed.current) setPhase('review');
    } catch (e) {
      if (alive.current && !closed.current) {
        setError(getErrorMessage(e, 'Could not prepare the review.'));
        setPhase('select');
      }
    } finally {
      if (alive.current && !closed.current) setBusy(false);
    }
  }
  const openReviewRef = useRef(openReview);
  useEffect(() => { openReviewRef.current = openReview; });

  useEffect(() => {
    if (syncWaitStart === null) return;
    const timer = setTimeout(() => { void openReviewRef.current(); }, SYNC_WAIT_LIMIT_MS);
    return () => clearTimeout(timer);
  }, [syncWaitStart]);

  const syncDone = syncWaitStart !== null && (
    (sync.dataUpdatedAt > syncWaitStart && !sync.data?.running) || sync.errorUpdatedAt > syncWaitStart
  );
  useEffect(() => {
    if (syncDone) void openReviewRef.current();
  }, [syncDone]);

  function leaveReview() {
    setPhase('select');
    setPreview(null);
    setError(null);
    setReviewIds(null);
    review.reset();
  }

  // Resolves false when the check failed or was replaced, so the review keeps its Check again button.
  async function recheckReview(): Promise<boolean> {
    setError(null);
    try {
      return (await review.recheck()) === 'applied';
    } catch (e) {
      if (alive.current) setError(getErrorMessage(e, 'Could not check pattern readiness.'));
      return false;
    }
  }

  const totalEligible = visiblePatterns.length;
  const isReadinessPreview = phase === 'select' && destination === 'community' && !!preview;
  let dialogTitle = 'Export patterns';
  let dialogSubtitle: string | null = 'Pick the patterns to download or check for AdSieve sharing.';
  if (phase === 'updating') {
    dialogTitle = 'Share to AdSieve';
    dialogSubtitle = 'Updating the AdSieve catalog...';
  } else if (phase === 'review') {
    dialogTitle = 'Share to AdSieve';
    dialogSubtitle = null;
  } else if (destination === 'community') {
    dialogTitle = 'Share to AdSieve';
    dialogSubtitle = isReadinessPreview
      ? 'Review which patterns are ready before submitting.'
      : 'Pick the patterns to check for AdSieve sharing.';
  }

  return (
    <>
    <Modal
      ariaLabelledBy={titleId}
      onClose={requestClose}
      closeOnEscape={!closeBlocked}
      panelClassName="w-full max-w-2xl max-h-[85vh] flex flex-col !overflow-hidden text-card-foreground"
    >
      <div className="shrink-0 flex items-start justify-between gap-3 p-4 border-b border-border">
        <div className="min-w-0">
          <h2 id={titleId} className={`text-lg font-semibold${dialogSubtitle ? ' mb-1' : ''}`}>{dialogTitle}</h2>
          {dialogSubtitle && (
            <p className="text-sm text-muted-foreground">{dialogSubtitle}</p>
          )}
        </div>
        <CloseButton onClick={requestClose} label="Close dialog" disabled={closeBlocked} className="shrink-0" />
      </div>
      {phase === 'select' && (
        <div className="shrink-0 px-4 py-3 border-b border-border space-y-2 text-sm">
          <label className="flex items-start gap-2 cursor-pointer pointer-coarse:min-h-11">
            <input
              type="radio"
              name="export-destination"
              checked={destination === 'download'}
              onChange={() => changeDestination('download')}
              className={`mt-0.5 accent-primary ${focusRing}`}
            />
            <span>
              <span className="font-medium">Download as JSON</span>
              <span className="block text-xs text-muted-foreground">
                One bundle file you can import into another MinusPod instance.
              </span>
            </span>
          </label>
          <label className="flex items-start gap-2 cursor-pointer pointer-coarse:min-h-11">
            <input
              type="radio"
              name="export-destination"
              checked={destination === 'community'}
              onChange={() => changeDestination('community')}
              className={`mt-0.5 accent-primary ${focusRing}`}
            />
            <span>
              <span className="font-medium">Check readiness</span>
              <span className="block text-xs text-muted-foreground">
                See which patterns pass the sharing quality checks. Nothing is sent until you confirm.
              </span>
            </span>
          </label>
        </div>
      )}

      {destination === 'community' && phase === 'updating' && (
        <div className="px-6 py-10 text-sm text-center text-muted-foreground flex-1" role="status">
          Updating the AdSieve catalog
        </div>
      )}

      {destination === 'community' && phase === 'review' && preview && (
        <AdSieveReviewStep
          preview={preview}
          patterns={new Map(patterns.map((p) => [p.id, p]))}
          overrides={patternOverrides}
          refreshing={review.refreshing}
          error={error}
          onOverride={review.editOverride}
          onTier={review.chooseTier}
          onTiers={review.chooseTiers}
          onRecheck={recheckReview}
          onBack={leaveReview}
          onClose={handleClose}
          onOpenPattern={onOpenPattern}
        />
      )}

      {destination === 'community' && phase === 'select' && preview && (
        <CommunityPreview
          preview={preview}
          patternsById={new Map(patterns.map((p) => [p.id, p]))}
          contributing={contributing}
          include={include}
          onInclude={(group, value) => setInclude((prev) => ({ ...prev, [group]: value }))}
          busy={busy}
          error={error}
          onSubmit={startSubmit}
          onBack={() => setPreview(null)}
          onClose={handleClose}
        />
      )}

      {phase === 'select' && (destination === 'download' || !preview) && (
        <>
          <div className="shrink-0 px-4 py-2 border-b border-border flex items-center justify-between text-sm">
            <Checkbox
              checked={allSelected}
              onChange={toggleAll}
              label={allSelected ? 'Deselect all' : 'Select all'}
              labelClassName=""
            />
            <span className="text-xs text-muted-foreground tabular-nums">
              {effectiveSelection.size} of {totalEligible} selected
            </span>
          </div>

          <div className="flex-1 min-h-0 overflow-y-auto p-4">
            {visiblePatterns.length === 0 && (
              <p className="text-sm text-muted-foreground text-center py-8">
                {destination === 'community'
                  ? 'Nothing to check. Edit an AdSieve pattern to submit your version as a variant.'
                  : 'No patterns match the current filters.'}
              </p>
            )}
            {hiddenAdSieve > 0 && (
              <p className="text-xs text-muted-foreground px-2 pb-2">
                Unchanged AdSieve patterns are left out; edit one to submit it as a variant.
              </p>
            )}
            {skippedSponsorBlock > 0 && (
              <p data-testid="sponsorblock-skipped" className="text-xs text-muted-foreground px-2 pb-2">
                {skippedSponsorBlock} {skippedSponsorBlock === 1 ? 'pattern' : 'patterns'} learned from SponsorBlock data left out, which cannot be shared to AdSieve.
              </p>
            )}
            <ul className="space-y-1">
              {visiblePatterns.map((p) => (
                <li key={p.id}>
                  <div className="-mx-2 flex items-start gap-2 px-2 py-1.5 rounded hover:bg-accent/50">
                    <Checkbox
                      checked={effectiveSelection.has(p.id)}
                      onChange={() => toggleOne(p.id)}
                      className="flex flex-1 min-w-0 items-start"
                      labelClassName="flex-1 min-w-0"
                      ariaLabel={`Select pattern ${p.id}`}
                      label={(
                        <>
                          <div className="flex flex-wrap items-center gap-1.5 text-sm">
                            <span className="font-mono text-xs text-muted-foreground">#{p.id}</span>
                            <span className="font-medium min-w-0 break-words">{patternSubjectName(p.sponsor, p.category) ?? UNKNOWN_SPONSOR}</span>
                            <ScopeBadge pattern={p} truncate />
                            {isAdSievePattern(p) && <PatternSourceBadge pattern={p} />}
                            {patternOverrides[p.id] && destination === 'community' && (
                              <Badge tone="warning">Edited</Badge>
                            )}
                          </div>
                          {p.text_template && (
                            <div className="text-xs text-muted-foreground truncate">
                              {p.text_template.length > 100 ? `${p.text_template.substring(0, 100)}...` : p.text_template}
                            </div>
                          )}
                        </>
                      )}
                    />
                    {destination === 'community' && !isAdSievePattern(p) && (
                      <button
                        type="button"
                        className={`shrink-0 ${btnBase} ${btnOutline}`}
                        onClick={() => setExpandedRowId((prev) => (prev === p.id ? null : p.id))}
                      >
                        {expandedRowId === p.id ? 'Close' : 'Edit'}
                      </button>
                    )}
                  </div>
                  {destination === 'community' && expandedRowId === p.id && !isAdSievePattern(p) && (
                    <PatternExportEditRow
                      className="sm:ml-6 mt-1 mb-2"
                      patternId={p.id}
                      baseSponsor={p.sponsor || ''}
                      baseAliases={[]}
                      override={patternOverrides[p.id]}
                      onChange={(next: PatternOverride | undefined) => {
                        // Any edit invalidates the last check; it must re-run against the new override map.
                        setPreview(null);
                        setPatternOverrides((prev) => {
                          const copy = { ...prev };
                          if (next) copy[p.id] = next;
                          else delete copy[p.id];
                          return copy;
                        });
                      }}
                    />
                  )}
                </li>
              ))}
            </ul>
          </div>

          <div className="shrink-0 p-4 border-t border-border space-y-3">
            {destination === 'download' && (
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
                <Checkbox
                  checked={includeDisabled}
                  onChange={setIncludeDisabled}
                  label="Include disabled patterns"
                  labelClassName=""
                />
                <Checkbox
                  checked={includeCorrections}
                  onChange={setIncludeCorrections}
                  label="Include correction history"
                  labelClassName=""
                />
              </div>
            )}

            {error && (
              <p role="alert" className="text-sm text-destructive">{error}</p>
            )}

            <div className="flex justify-end gap-2 max-sm:[&>*]:flex-auto">
              <button
                type="button"
                onClick={requestClose}
                disabled={busy}
                className={`${dialogFooterBtn} ${btnOutline}`}
              >
                Cancel
              </button>
              {destination === 'download' ? (
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={downloadSelected}
                    disabled={effectiveSelection.size === 0}
                    className={`${dialogFooterBtn} ${btnPrimary} max-sm:w-full`}
                  >
                    Export {effectiveSelection.size} pattern{effectiveSelection.size === 1 ? '' : 's'}
                  </button>
                </DemoDisabled>
              ) : (
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={runPreview}
                    disabled={effectiveSelection.size === 0 || busy}
                    className={`${dialogFooterBtn} ${btnPrimary} max-sm:w-full`}
                  >
                    {busy ? 'Checking...' : 'Check readiness'}
                  </button>
                </DemoDisabled>
              )}
            </div>
          </div>
        </>
      )}
    </Modal>
    {confirmation}
    </>
  );
}

// Narrowest tier as a badge, then the wider ones the pattern could also use, on the row's one meta line.
function TierLabel({ tier }: { tier: BundlePreview['tiers'][number] | undefined }) {
  if (!tier) return null;
  const wider = tier.allowed.filter((t) => t !== tier.narrowest);
  return (
    <>
      <Badge tone="secondary" title={`Shared at the ${TIER_LABEL[tier.narrowest]} tier`}>
        {TIER_LABEL[tier.narrowest]}
      </Badge>
      {wider.length > 0 && (
        <span className="text-xs text-muted-foreground">also {wider.map((t) => TIER_LABEL[t]).join(', ')}</span>
      )}
    </>
  );
}

// A readiness group. The include checkbox sits beside the disclosure, never inside its summary;
// a group that cannot be submitted keeps the slot as a hidden spacer so every header lines up.
function PreviewGroup({ label, include, children }: {
  label: string; include: { checked: boolean; onChange: (value: boolean) => void } | 'spacer' | null; children: ReactNode;
}) {
  return (
    <div className="flex items-start gap-1">
      {include === 'spacer' ? (
        <span aria-hidden="true" className="w-4 shrink-0" />
      ) : include && (
        <Checkbox
          checked={include.checked}
          onChange={include.onChange}
          ariaLabel={`Include ${label}`}
          className="h-5 shrink-0"
        />
      )}
      <details open className="text-sm min-w-0 flex-1">
        <summary className={`cursor-pointer font-medium mb-2 ${focusRing}`}>{label}</summary>
        <ul className="space-y-2 pl-3">{children}</ul>
      </details>
    </div>
  );
}

function CommunityPreview({
  preview, patternsById, contributing, include, onInclude, busy, error, onSubmit, onBack, onClose,
}: {
  preview: BundlePreview;
  patternsById: Map<number, AdPattern>;
  contributing: boolean;
  include: ReadyGroups;
  onInclude: (group: keyof ReadyGroups, value: boolean) => void;
  busy: boolean;
  error: string | null;
  onSubmit: () => void;
  onBack: () => void;
  onClose: () => void;
}) {
  const { ready_count, warning_count, rejected_count, rejected, warnings, omitted_count, omitted_reasons } = preview;
  const tierById = new Map((preview.tiers ?? []).map((t) => [t.id, t]));
  const { clean, warned } = readyGroupIds(preview);
  const readyTotal = clean.length + warned.length;
  const chosen = (include.clean ? clean.length : 0) + (include.warned ? warned.length : 0);
  const leftOut = [
    omitted_reasons.disabled > 0 && `${omitted_reasons.disabled} disabled`,
    omitted_reasons.unused > 0 && `${omitted_reasons.unused} not matched recently`,
    omitted_reasons.submitted > 0 && `${omitted_reasons.submitted} already submitted`,
    (omitted_reasons.queued ?? 0) > 0 && `${omitted_reasons.queued} waiting for automatic review`,
  ].filter(Boolean).join(', ');
  return (
    <>
      <div className="shrink-0 px-4 py-3 border-b border-border text-sm">
        <p>
          <span className="font-medium">{ready_count}</span> ready
          {warning_count > 0 && <> ({warning_count} with warnings)</>},{' '}
          <span className="font-medium">{rejected_count}</span> rejected
          {omitted_count > 0 && <>, {omitted_count} left out: {leftOut}</>}.
        </p>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3">
        {warnings.length === 0 && rejected.length === 0 && clean.length === 0 && (
          <p className="text-sm text-muted-foreground text-center py-8">
            {ready_count > 0
              ? (omitted_count > 0 ? 'All checked patterns are ready.' : 'All selected patterns are ready.')
              : 'No selected pattern could be checked.'}
          </p>
        )}
        {clean.length > 0 && (
          <PreviewGroup label={`Ready (${clean.length})`} include={{ checked: include.clean, onChange: (v) => onInclude('clean', v) }}>
            {clean.map((id) => {
              const p = patternsById.get(id);
              return (
                <li key={id} className="border-l-2 border-success pl-2">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="font-mono text-xs text-muted-foreground">#{id}</span>
                    <span className="font-medium min-w-0 break-words">{patternSubjectName(p?.sponsor, p?.category) ?? UNKNOWN_SPONSOR}</span>
                    <TierLabel tier={tierById.get(id)} />
                  </div>
                </li>
              );
            })}
          </PreviewGroup>
        )}
        {warnings.length > 0 && (
          <PreviewGroup
            label={`Ready with warnings (${warnings.length})`}
            include={{ checked: include.warned, onChange: (v) => onInclude('warned', v) }}
          >
            {warnings.map((w) => (
              <li key={w.id} className="border-l-2 border-warning pl-2">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="font-mono text-xs text-muted-foreground">#{w.id}</span>
                  <span className="font-medium">{patternSubjectName(w.sponsor, patternsById.get(w.id)?.category) ?? UNKNOWN_SPONSOR}</span>
                  <TierLabel tier={tierById.get(w.id)} />
                </div>
                <ul className="text-xs text-muted-foreground list-disc pl-5">
                  {w.warnings.map((item) => <li key={item.code}>{item.message}</li>)}
                </ul>
              </li>
            ))}
          </PreviewGroup>
        )}
        {rejected.length > 0 && (
          <PreviewGroup label={`Rejected patterns (${rejected.length})`} include={readyTotal > 0 ? 'spacer' : null}>
            {rejected.map((r) => (
              <li key={r.id} className="border-l-2 border-destructive pl-2">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-xs text-muted-foreground">#{r.id}</span>
                  <span className="font-medium">{patternSubjectName(r.sponsor, patternsById.get(r.id)?.category) ?? UNKNOWN_SPONSOR}</span>
                </div>
                <ul className="text-xs text-muted-foreground list-disc pl-5">
                  {r.reasons.map((reason, i) => <li key={i}>{reason}</li>)}
                </ul>
              </li>
            ))}
          </PreviewGroup>
        )}
      </div>
      <div className="p-4 border-t border-border space-y-3">
        {ready_count > 0 && !contributing && (
          <p className="text-xs text-muted-foreground">
            To submit these to AdSieve, choose Receive and contribute in Settings.
          </p>
        )}
        {ready_count > 0 && contributing && chosen === 0 && (
          <p className="text-xs text-muted-foreground">Choose at least one group to submit.</p>
        )}
        {ready_count > 0 && contributing && chosen > 0 && chosen < readyTotal && (
          <p className="text-xs text-muted-foreground">{chosen} of {readyTotal} ready patterns go to review.</p>
        )}
        {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
        <div className="flex justify-end gap-2 max-sm:[&>*]:flex-auto">
          <button
            type="button"
            onClick={onBack}
            className={`${dialogFooterBtn} ${btnOutline}`}
          >
            Back
          </button>
          {ready_count > 0 && contributing ? (
            <DemoDisabled>
              <button type="button" onClick={onSubmit} disabled={busy || chosen === 0} className={`${dialogFooterBtn} ${btnPrimary}`}>
                Submit to AdSieve
              </button>
            </DemoDisabled>
          ) : (
            <button
              type="button"
              onClick={onClose}
              className={`${dialogFooterBtn} ${btnPrimary}`}
            >
              Close
            </button>
          )}
        </div>
      </div>
    </>
  );
}

export function PatternExportDialog({ open, patterns, onClose, onOpenPattern, initialDestination, checkOnOpen }: Props) {
  if (!open) return null;
  return <PatternExportDialogImpl patterns={patterns} onClose={onClose} onOpenPattern={onOpenPattern} initialDestination={initialDestination} checkOnOpen={checkOnOpen} />;
}
