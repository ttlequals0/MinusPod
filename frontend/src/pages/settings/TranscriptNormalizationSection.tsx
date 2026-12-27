import { Plus } from 'lucide-react';
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import CollapsibleSection, {
  useCollapsibleOpen, useSectionVisible,
} from '../../components/CollapsibleSection';
import { getNormalizations, deleteNormalization } from '../../api/sponsors';
import { getErrorMessage } from '../../api/client';
import { SponsorNormalization } from '../../api/types';
import NormalizationEditModal from '../../components/NormalizationEditModal';
import { ConfirmModal } from '../../components/Modal';
import QueryError from '../../components/QueryError';
import { SkeletonRows } from '../../components/Skeleton';
import { btnBase, btnPrimary, btnOutline, btnDestructiveOutline } from '../../components/buttonStyles';
import { tableActionBtn } from '../../components/rowActionStyles';
import { tableBody, tableCard, tableHead, tableRow, td, tdEmpty, th, thBase } from '../../components/tableStyles';
import { badgeBase, tint } from '../../components/badgeStyles';
import { DemoDisabled } from '../../components/DemoDisabled';

const STORAGE_KEY = 'settings-section-transcript-normalization';

function TranscriptNormalizationSection() {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState<SponsorNormalization | null | undefined>(undefined);
  const [deleteId, setDeleteId] = useState<number | null>(null);
  // The rule list is unbounded, so fetch it only while the section is on
  // screen rather than on every Settings page load.
  const [open, setOpen] = useCollapsibleOpen(STORAGE_KEY);
  const visible = useSectionVisible(STORAGE_KEY, open);

  const { data: norms, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ['normalizations'],
    queryFn: getNormalizations,
    enabled: visible,
  });

  const del = useMutation({
    mutationFn: (id: number) => deleteNormalization(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['normalizations'] });
      setDeleteId(null);
    },
  });

  return (
    <CollapsibleSection
      title="Transcript normalization"
      subtitle="Corrections applied to the transcript before ad detection runs."
      storageKey={STORAGE_KEY}
      onToggle={setOpen}
    >
      <p className="text-sm text-muted-foreground mb-4">
        Fixes misheard words, phrases, numbers, sponsor names and URLs, so one sponsor pattern matches every variant.
      </p>
      {isLoading || !visible ? (
        <SkeletonRows count={4} />
      ) : error ? (
        <QueryError title="Could not load normalizations." onRetry={() => void refetch()} retrying={isFetching} />
      ) : (
        <div>
          <div className="flex items-center justify-between mb-4">
            <div className="text-sm text-muted-foreground">{norms?.length || 0} rules</div>
            <button
              type="button"
              onClick={() => setEditing(null)}
              className={`${btnBase} ${btnPrimary}`}
            >
              <Plus className="w-4 h-4" aria-hidden="true" />
              Add normalization
            </button>
          </div>

          {/* Mobile cards */}
          <div className="sm:hidden space-y-3">
            {norms?.map((n) => (
              <div key={n.id} className="bg-muted/40 rounded-lg border border-border p-4">
                <div className="flex items-start justify-between gap-2 mb-2">
                  <span className="text-sm font-mono text-foreground break-all">{n.terms}</span>
                  <span className={`${badgeBase} shrink-0 ${tint.neutral}`}>{n.category}</span>
                </div>
                <div className="text-sm text-foreground mb-3 break-all">
                  <span className="text-muted-foreground">→ </span>{n.canonical}
                </div>
                <div className="flex gap-2">
                  <button onClick={() => setEditing(n)} className={`${btnBase} ${btnOutline}`}>Edit</button>
                  <DemoDisabled>
                    <button onClick={() => setDeleteId(n.id)} className={`${btnBase} ${btnDestructiveOutline}`}>Delete</button>
                  </DemoDisabled>
                </div>
              </div>
            ))}
            {norms?.length === 0 && (
              <div className="bg-card rounded-lg border border-border p-8 text-center text-muted-foreground">No normalizations yet.</div>
            )}
          </div>

          {/* Desktop table */}
          <div className={`hidden sm:block ${tableCard}`}>
            <div className="overflow-x-auto">
              <table className="w-full table-fixed">
                <colgroup>
                  <col className="w-[34%]" />
                  <col className="w-[30%]" />
                  <col className="w-[14%]" />
                  <col className="w-[22%]" />
                </colgroup>
                <thead className={tableHead}>
                  <tr>
                    <th className={th}>Pattern</th>
                    <th className={th}>Replacement</th>
                    <th className={th}>Category</th>
                    <th className={`${thBase} px-2 text-left`}>Actions</th>
                  </tr>
                </thead>
                <tbody className={tableBody}>
                  {norms?.map((n) => (
                    <tr key={n.id} className={tableRow}>
                      <td className={`${td} overflow-hidden`}><span className="text-sm font-mono text-foreground truncate block">{n.terms}</span></td>
                      <td className={`${td} overflow-hidden`}><span className="text-sm text-foreground truncate block">{n.canonical}</span></td>
                      <td className={`${td} whitespace-nowrap`}>
                        <span className={`${badgeBase} ${tint.neutral}`}>{n.category}</span>
                      </td>
                      <td className="px-2 py-3 whitespace-nowrap text-xs">
                        <div className="flex gap-1">
                          <button onClick={() => setEditing(n)} className={`${tableActionBtn} ${btnOutline}`}>Edit</button>
                          <DemoDisabled>
                            <button onClick={() => setDeleteId(n.id)} className={`${tableActionBtn} ${btnDestructiveOutline}`}>Delete</button>
                          </DemoDisabled>
                        </div>
                      </td>
                    </tr>
                  ))}
                  {norms?.length === 0 && (
                    <tr><td colSpan={4} className={tdEmpty}>No normalizations yet.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {editing !== undefined && (
            <NormalizationEditModal
              normalization={editing}
              onClose={() => setEditing(undefined)}
              onSaved={() => setEditing(undefined)}
            />
          )}

          {deleteId !== null && (
            <ConfirmModal
              title="Delete normalization?"
              confirmLabel="Delete normalization"
              pending={del.isPending}
              onCancel={() => { del.reset(); setDeleteId(null); }}
              onConfirm={() => del.mutate(deleteId)}
            >
              <p className="text-muted-foreground">This permanently removes the rule.</p>
              {del.isError && (
                <p role="alert" className="text-sm text-destructive">
                  {getErrorMessage(del.error, 'Could not delete normalization.')}
                </p>
              )}
            </ConfirmModal>
          )}
        </div>
      )}
    </CollapsibleSection>
  );
}

export default TranscriptNormalizationSection;
