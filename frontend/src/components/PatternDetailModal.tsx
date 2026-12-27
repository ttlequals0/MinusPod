import { Link } from 'react-router';
import { Plus } from 'lucide-react';
import { useDraftClose } from '../hooks/useDraftClose';
import { useEffect, useId, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AdPattern, isAdSievePattern, isSponsorBlockPattern, updatePattern, deletePattern, splitPattern, describePatternAudioOutcome } from '../api/patterns';
import { getSponsors, addSponsor } from '../api/sponsors';
import { getErrorMessage } from '../api/client';
import { ScopeBadge } from './ScopeBadge';
import { usePlatformNames } from '../hooks/usePlatformNames';
import { SegmentCategoryBadge } from './SegmentCategoryBadge';
import { CleanupQueuedBadge } from './PatternStateCell';
import { ConfirmModal, Modal, dialogFooterBtn, dialogFooterGrid } from './Modal';
import Checkbox from './Checkbox';
import {
  SEGMENT_CATEGORIES,
  SEGMENT_CATEGORY_DESCRIPTIONS,
  SEGMENT_CATEGORY_LABELS,
  patternSubjectName,
  type SegmentCategory,
} from '../utils/segmentCategory';
import { btnBase, btnPrimary, btnOutline, btnDestructiveOutline } from './buttonStyles';
import { focusRing, inputBase, labelBase, selectBase, textareaBase } from './fieldStyles';
import { subCard } from './pageStyles';
import StatTile from './StatTile';
import { DemoDisabled } from './DemoDisabled';
import PatternAudioSection from './PatternAudioSection';
import PageTabs from './PageTabs';
import { AdSieveSharePanel, canSharePattern } from './AdSieveSharePanel';
import { useCommunitySyncStatus } from '../hooks/useCommunitySyncStatus';
import AdSieveVoteButtons, { isVotable } from './AdSieveVoteButtons';
import { AdSieveStateBadges, hasAdSieveStateBadges } from './AdSieveStateBadges';
import { formatDateTimeSeconds } from '../utils/format';

type DialogTab = 'details' | 'audio' | 'share';
const BASE_TABS = [
  { value: 'details', label: 'Details' },
  { value: 'audio', label: 'Audio' },
] as const;
const SHARE_TAB = { value: 'share', label: 'Share' } as const;

// Variants arrive as a JSON-encoded string array (often "[]") or plain text.
function formatVariantList(raw?: string | null): string[] {
  if (!raw) return [];
  const trimmed = raw.trim();
  if (!trimmed || trimmed === '[]') return [];
  if (trimmed.startsWith('[')) {
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (Array.isArray(parsed)) {
        return parsed.map((v) => String(v).trim()).filter(Boolean);
      }
    } catch { /* fall back to literal text */ }
  }
  return [trimmed];
}

interface PatternDetailModalProps {
  pattern: AdPattern;
  onClose: () => void;
  onSave: () => void;
}

function PatternDetailModal({ pattern, onClose, onSave }: PatternDetailModalProps) {
  const queryClient = useQueryClient();
  const fieldId = useId();
  const titleId = `${fieldId}-title`;
  const [isEditing, setIsEditing] = useState(false);
  const [requestedTab, setTab] = useState<DialogTab>('details');
  const { canContribute } = useCommunitySyncStatus();
  const showShare = canContribute && canSharePattern(pattern);
  const tab: DialogTab = requestedTab === 'share' && !showShare ? 'details' : requestedTab;
  const dialogTabs = showShare ? [...BASE_TABS, SHARE_TAB] : BASE_TABS;
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const initialDraft = () => ({
    text_template: pattern.text_template || '',
    sponsor: pattern.sponsor || '',
    category: (pattern.category || '') as SegmentCategory | '',
    is_active: pattern.is_active,
    disabled_reason: pattern.disabled_reason || '',
  });
  const [editedPattern, setEditedPattern] = useState(initialDraft);
  const dirty = isEditing && (editedPattern.text_template !== (pattern.text_template || '')
    || editedPattern.sponsor !== (pattern.sponsor || '') || editedPattern.category !== (pattern.category || '')
    || editedPattern.is_active !== pattern.is_active || editedPattern.disabled_reason !== (pattern.disabled_reason || ''));
  const textTemplateRef = useRef<HTMLTextAreaElement>(null);

  // Auto-grow the textarea to fit its content so view and edit render at the
  // same height. Clamped between min-h-[160px] and max-h-[400px] in CSS.
  useEffect(() => {
    if (!isEditing) return;
    const ta = textTemplateRef.current;
    if (!ta) return;
    ta.style.height = 'auto';
    ta.style.height = `${Math.min(ta.scrollHeight, 400)}px`;
  }, [isEditing, tab, editedPattern.text_template]);

  // Fetch sponsors for autocomplete
  const { data: sponsors } = useQuery({
    queryKey: ['sponsors'],
    queryFn: () => getSponsors(),
  });

  // Check if entered sponsor exists in list
  const sponsorExists = sponsors?.some(s =>
    s.name.toLowerCase() === editedPattern.sponsor.toLowerCase()
  );
  const showAddSponsorButton = editedPattern.sponsor.trim() && !sponsorExists;

  // Mutation to add new sponsor
  const addSponsorMutation = useMutation({
    mutationFn: (name: string) => addSponsor({ name }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['sponsors'] });
    },
  });

  const handleAddSponsor = async () => {
    if (editedPattern.sponsor.trim()) {
      await addSponsorMutation.mutateAsync(editedPattern.sponsor.trim());
    }
  };

  const updateMutation = useMutation({
    mutationFn: () => updatePattern(pattern.id, {
      text_template: editedPattern.text_template || undefined,
      sponsor: editedPattern.sponsor || undefined,
      // '' means the user picked Uncategorized; null tells the API to clear.
      category: editedPattern.category === '' ? null : editedPattern.category,
      is_active: editedPattern.is_active,
      disabled_reason: editedPattern.disabled_reason || undefined,
    }),
    onSuccess: () => {
      setIsEditing(false);
      onSave();
    },
  });

  const platformName = usePlatformNames();
  const deleteMutation = useMutation({
    mutationFn: () => deletePattern(pattern.id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['patterns'] });
      onClose();
    },
  });

  const splitMutation = useMutation({
    mutationFn: () => splitPattern(pattern.id),
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['patterns'] });
      // Stay open when the new patterns got no audio, so the reason is read before the dialog goes
      if (!describePatternAudioOutcome(result)) onClose();
    },
  });

  // Local on purpose: this one keeps the seconds that the shared formatDateTime drops.
  const formatDate = formatDateTimeSeconds;

  const splitLabel = splitMutation.isPending ? 'Splitting...' : 'Split';
  const saveLabel = updateMutation.isPending ? 'Saving...' : 'Save';
  const busy = updateMutation.isPending || deleteMutation.isPending || splitMutation.isPending;
  const { requestClose, confirmation } = useDraftClose(dirty, onClose, busy);
  const introVariants = formatVariantList(pattern.intro_variants);
  const outroVariants = formatVariantList(pattern.outro_variants);

  const closeButton = (
    <button type="button" onClick={requestClose} disabled={busy} className={`${dialogFooterBtn} max-sm:w-full ${btnOutline}`}>Close</button>
  );

  return (
    <>
    <Modal
      ariaLabelledBy={titleId}
      onClose={requestClose}
      closeDisabled={busy}
      closeOnEscape={!busy}
      panelClassName="max-w-2xl w-full"
      header={(
        <div className="flex-1 min-w-0">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 min-w-0">
            <h2 id={titleId} className="text-lg font-semibold text-foreground">
              Pattern #{pattern.id}
            </h2>
            <ScopeBadge pattern={pattern} />
            <SegmentCategoryBadge category={pattern.category} />
            {pattern.cleanup_queued && <CleanupQueuedBadge />}
          </div>
          {/* -mb-[17px] lays the tab rule over the header rule below the 16px padding */}
          <div className="mt-3 -mb-[17px]">
            <PageTabs id="pattern-dialog" label="Pattern sections" tabs={dialogTabs} active={tab} onChange={setTab} flush />
          </div>
        </div>
      )}
      footer={tab === 'share' ? (
        <div className="flex w-full justify-end">
          {closeButton}
        </div>
      ) : (
        <div className={`flex flex-nowrap items-start justify-between gap-2 w-full ${dialogFooterGrid}`}>
          <div className="flex flex-nowrap items-start gap-1 sm:gap-2 max-sm:contents">
            {pattern.is_active && (
              <div className="flex max-sm:contents flex-col items-start gap-1">
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={() => splitMutation.mutate()}
                    disabled={!pattern.can_split || busy}
                    aria-describedby={!pattern.can_split ? `split-reason-${pattern.id}` : undefined}
                    title={pattern.can_split ? undefined : 'No reliable ad boundary found.'}
                    className={`${dialogFooterBtn} max-sm:w-full ${btnOutline}`}
                  >
                    {splitLabel}
                  </button>
                </DemoDisabled>
                {!pattern.can_split && (
                  <span id={`split-reason-${pattern.id}`} className="hidden sm:block text-xs text-muted-foreground">
                    No reliable ad boundary found.
                  </span>
                )}
              </div>
            )}
            <DemoDisabled>
              <button
                type="button"
                onClick={() => { deleteMutation.reset(); setShowDeleteConfirm(true); }}
                disabled={busy}
                className={`${dialogFooterBtn} max-sm:w-full ${btnDestructiveOutline}`}
              >
                Delete
              </button>
            </DemoDisabled>
          </div>
          <div className="flex flex-nowrap items-center gap-1 sm:gap-2 max-sm:contents">
            {isEditing ? (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => { setEditedPattern(initialDraft()); setIsEditing(false); }}
                  className={`${dialogFooterBtn} max-sm:w-full ${btnOutline}`}
                >
                  Cancel
                </button>
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={() => updateMutation.mutate()}
                    disabled={busy}
                    className={`${dialogFooterBtn} max-sm:w-full ${btnPrimary}`}
                  >
                    {saveLabel}
                  </button>
                </DemoDisabled>
              </>
            ) : (
              <>
                {closeButton}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => { setTab('details'); setIsEditing(true); }}
                  className={`${dialogFooterBtn} max-sm:w-full ${btnPrimary}`}
                >
                  Edit
                </button>
              </>
            )}
          </div>
        </div>
      )}
    >
      <div role="tabpanel" id="pattern-dialog-panel-details" aria-labelledby="pattern-dialog-tab-details" tabIndex={0}
        hidden={tab !== 'details'} className={`p-4 space-y-4 ${focusRing}`}>
        {/* Stats Row */}
        <div className="grid grid-cols-[repeat(auto-fit,minmax(7rem,1fr))] gap-2 sm:gap-4">
          <StatTile label="Confirmations" value={pattern.confirmation_count} tone="success" />
          <StatTile label="False positives" value={pattern.false_positive_count} tone="destructive" />
          <StatTile label="Status" value={pattern.is_active ? 'Active' : 'Inactive'} />
        </div>

        {isAdSievePattern(pattern) && pattern.community_id && (
          <p className="text-xs text-muted-foreground">
            AdSieve ID: <span className="break-all">{pattern.community_id}</span>
            {pattern.protected_from_sync && <> <span className="whitespace-nowrap">(protected from sync)</span></>}
          </p>
        )}

        {isSponsorBlockPattern(pattern) && (
          <p className="text-xs text-muted-foreground">Learned from SponsorBlock data, which cannot be shared to AdSieve.</p>
        )}

        {isVotable(pattern) ? (
          <div className={`${subCard} p-3 flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3`}>
            <div className="min-w-0 space-y-1">
              <p className="text-sm font-medium text-foreground">Your vote on AdSieve</p>
              <p className="text-xs text-muted-foreground">
                {pattern.community_vote === 'up' ? 'You upvoted this pattern.'
                  : pattern.community_vote === 'down' ? 'You downvoted this pattern, so it stays off here.'
                    : 'You have not voted on this pattern.'}
              </p>
              {hasAdSieveStateBadges(pattern) && (
                <div className="flex flex-wrap items-center gap-1"><AdSieveStateBadges pattern={pattern} /></div>
              )}
            </div>
            <AdSieveVoteButtons pattern={pattern} variant="dialog" />
          </div>
        ) : hasAdSieveStateBadges(pattern) && (
          <div className="flex flex-wrap items-center gap-1.5">
            <AdSieveStateBadges pattern={pattern} />
          </div>
        )}

        {/* Editable Fields */}
        {isEditing ? (
          <div className="space-y-4">
            <div>
              <label htmlFor="pattern-sponsor" className={labelBase}>
                Sponsor
              </label>
              <div className="flex gap-2">
                <input
                  id="pattern-sponsor"
                  type="text"
                  list="sponsor-suggestions"
                  value={editedPattern.sponsor}
                  onChange={(e) => setEditedPattern(prev => ({ ...prev, sponsor: e.target.value }))}
                  placeholder="Start typing to see suggestions..."
                  className={`flex-1 min-w-0 ${inputBase}`}
                />
                {showAddSponsorButton && (
                  <button
                    type="button"
                    onClick={handleAddSponsor}
                    disabled={addSponsorMutation.isPending}
                    className={`${btnBase} ${btnPrimary}`}
                  >
                    <Plus className="w-4 h-4" aria-hidden="true" />
                    {addSponsorMutation.isPending ? 'Adding...' : 'Add sponsor'}
                  </button>
                )}
              </div>
              <datalist id="sponsor-suggestions">
                {sponsors?.map((s) => (
                  <option key={s.id} value={s.name} />
                ))}
              </datalist>
              {showAddSponsorButton && (
                <p className="text-xs text-muted-foreground mt-1">
                  "{editedPattern.sponsor}" is not in the sponsor list. Select "Add sponsor" to add it.
                </p>
              )}
              {addSponsorMutation.isError && (
                <p role="alert" className="text-xs text-destructive mt-1">
                  {getErrorMessage(addSponsorMutation.error, 'Could not add sponsor.')}
                </p>
              )}
            </div>

            <div>
              <label htmlFor="pattern-category" className={labelBase}>
                Category
              </label>
              <select
                id="pattern-category"
                value={editedPattern.category}
                onChange={(e) => setEditedPattern(prev => ({
                  ...prev, category: e.target.value as SegmentCategory | '',
                }))}
                className={`w-full ${selectBase}`}
                aria-describedby="pattern-category-help"
              >
                <option value="">Uncategorized</option>
                {SEGMENT_CATEGORIES.map((c) => (
                  <option key={c} value={c} title={SEGMENT_CATEGORY_DESCRIPTIONS[c]}>
                    {SEGMENT_CATEGORY_LABELS[c]}
                  </option>
                ))}
              </select>
              <p id="pattern-category-help" className="text-xs text-muted-foreground mt-1">
                Each feed's segment actions decide what happens to matches.
                Uncategorized patterns count as Sponsor.
              </p>
            </div>

            <div>
              <label htmlFor="pattern-text-template" className={labelBase}>
                Text template
              </label>
              <textarea
                id="pattern-text-template"
                ref={textTemplateRef}
                value={editedPattern.text_template}
                onChange={(e) => setEditedPattern(prev => ({ ...prev, text_template: e.target.value }))}
                className={`w-full ${textareaBase} font-mono min-h-[160px] max-h-[400px] resize-y overflow-auto`}
              />
            </div>

            <div className="flex items-center gap-4">
              <Checkbox
                checked={editedPattern.is_active}
                onChange={(v) => setEditedPattern(prev => ({ ...prev, is_active: v }))}
                label="Active"
              />
            </div>

            {!editedPattern.is_active && (
              <div>
                <label htmlFor="pattern-disabled-reason" className={labelBase}>
                  Disabled reason
                </label>
                <input
                  id="pattern-disabled-reason"
                  type="text"
                  value={editedPattern.disabled_reason}
                  onChange={(e) => setEditedPattern(prev => ({ ...prev, disabled_reason: e.target.value }))}
                  placeholder="Reason for disabling..."
                  className={`w-full ${inputBase}`}
                />
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-4">
            <div>
              <div className="text-xs font-medium text-muted-foreground mb-1">
                Sponsor
              </div>
              <div className="text-foreground">
                {pattern.sponsor
                  || (pattern.source === 'sponsorblock' && patternSubjectName(null, pattern.category, pattern.source))
                  || (patternSubjectName(null, pattern.category) ? 'None, a show-level pattern' : '(Unknown)')}
              </div>
            </div>

            <div>
              <div className="text-xs font-medium text-muted-foreground mb-1">
                Text template
              </div>
              <div className="text-sm text-foreground bg-secondary/50 rounded p-3 font-mono whitespace-pre-wrap min-h-[160px] max-h-[400px] overflow-auto">
                {pattern.text_template || '(No template)'}
              </div>
            </div>

            {introVariants.length > 0 && (
              <div>
                <div className="text-xs font-medium text-muted-foreground mb-1">
                  Intro variants
                </div>
                <ul className="list-disc pl-5 text-sm text-muted-foreground space-y-0.5">
                  {introVariants.map((variant, idx) => <li key={idx}>{variant}</li>)}
                </ul>
              </div>
            )}

            {outroVariants.length > 0 && (
              <div>
                <div className="text-xs font-medium text-muted-foreground mb-1">
                  Outro variants
                </div>
                <ul className="list-disc pl-5 text-sm text-muted-foreground space-y-0.5">
                  {outroVariants.map((variant, idx) => <li key={idx}>{variant}</li>)}
                </ul>
              </div>
            )}

            {pattern.disabled_reason && (
              <div>
                <div className="text-xs font-medium text-muted-foreground mb-1">
                  Disabled reason
                </div>
                <div className="text-sm text-destructive">
                  {pattern.disabled_reason}
                </div>
              </div>
            )}
          </div>
        )}

        {/* Metadata */}
        <div className="border-t border-border pt-4 mt-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-sm">
            <div>
              <span className="text-muted-foreground">Created:</span>
              <span className="ml-2 text-foreground">{formatDate(pattern.created_at)}</span>
            </div>
            <div>
              <span className="text-muted-foreground">Last matched:</span>
              <span className="ml-2 text-foreground">{formatDate(pattern.last_matched_at)}</span>
            </div>
            {pattern.dai_platform && (
              <div>
                <span className="text-muted-foreground">DAI platform:</span>
                <span className="ml-2 text-foreground break-words">{platformName(pattern.dai_platform)}</span>
              </div>
            )}
            {pattern.podcast_slug && (
              <div>
                <span className="text-muted-foreground">Podcast:</span>
                <Link
                  to={`/feeds/${pattern.podcast_slug}`}
                  onClick={onClose}
                  className={`ml-2 text-primary hover:underline break-all ${focusRing}`}
                >
                  {pattern.podcast_slug}
                </Link>
              </div>
            )}
            {pattern.created_from_episode_id && (
              <div>
                <span className="text-muted-foreground">Origin episode:</span>
                <span className="ml-2 text-foreground font-mono text-xs break-all">{pattern.created_from_episode_id}</span>
              </div>
            )}
          </div>
        </div>
      </div>
      {/* Mounted while hidden so an Edit edges draft and its queries survive a tab switch */}
      <div role="tabpanel" id="pattern-dialog-panel-audio" aria-labelledby="pattern-dialog-tab-audio" tabIndex={0}
        hidden={tab !== 'audio'} className={`p-4 space-y-4 ${focusRing}`}>
        <PatternAudioSection pattern={pattern} active={tab === 'audio'} />
      </div>

      {showShare && (
        <div role="tabpanel" id="pattern-dialog-panel-share" aria-labelledby="pattern-dialog-tab-share" tabIndex={0}
          hidden={tab !== 'share'} className={`p-4 space-y-4 ${focusRing}`}>
          <AdSieveSharePanel pattern={pattern} active={tab === 'share'} unsaved={dirty} />
        </div>
      )}

      {splitMutation.data && describePatternAudioOutcome(splitMutation.data) && (
        <div className="px-4 pb-4">
          <div role="status" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint">
            {`Pattern split. ${describePatternAudioOutcome(splitMutation.data)}`}
          </div>
        </div>
      )}

      {/* Error Display */}
      {(updateMutation.isError || splitMutation.isError) && (
        <div className="px-4 pb-4">
          <div role="alert" className="text-sm text-destructive-on-tint border border-destructive/40 bg-destructive/10 rounded p-3">
            {splitMutation.isError
              ? getErrorMessage(splitMutation.error, 'Could not split pattern.')
              : 'Could not save changes. Try again.'}
          </div>
        </div>
      )}
    </Modal>
    {showDeleteConfirm && (
      <ConfirmModal
        title={`Delete pattern #${pattern.id}?`}
        confirmLabel="Delete pattern"
        busyLabel="Deleting..."
        pending={deleteMutation.isPending}
        onCancel={() => { deleteMutation.reset(); setShowDeleteConfirm(false); }}
        onConfirm={() => deleteMutation.mutate()}
      >
        <p>This permanently deletes the pattern and its audio fingerprints.</p>
        {deleteMutation.isError && (
          <p role="alert" className="text-sm text-destructive">
            {getErrorMessage(deleteMutation.error, 'Could not delete pattern.')}
          </p>
        )}
      </ConfirmModal>
    )}
    {confirmation}
    </>
  );
}

export default PatternDetailModal;
