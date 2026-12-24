import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { addOneOff } from '../../api/youtube';
import { getErrorMessage } from '../../api/client';
import { inputBase } from '../../components/fieldStyles';
import { btnBase, btnPrimary } from '../../components/buttonStyles';
import { rowLabelTop } from './OverrideRows';
import { IS_DEMO } from '../../demo/flag';
import YouTubeOffNotice from '../../components/YouTubeOffNotice';

function AddOneOffRow({ slug, youtubeOff, pending = false, title }: { slug: string; youtubeOff: boolean; pending?: boolean; title?: string }) {
  const queryClient = useQueryClient();
  const [link, setLink] = useState('');
  const [error, setError] = useState<string | null>(null);
  const fieldId = useId();
  const mutation = useMutation({
    mutationFn: (url: string) => addOneOff(url),
    onSuccess: () => {
      setError(null);
      setLink('');
      queryClient.invalidateQueries({ queryKey: ['episodes', slug] });
      queryClient.invalidateQueries({ queryKey: ['feed', slug] });
      queryClient.invalidateQueries({ queryKey: ['feeds'] });
    },
    onError: (err) => setError(getErrorMessage(err)),
  });
  const url = link.trim();
  // Until the YouTube setting has loaded, a submit could reach a server that has YouTube off.
  const disabled = IS_DEMO || youtubeOff || pending;
  const showOffNotice = youtubeOff && !IS_DEMO;

  return (
    <form
      className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm"
      title={title}
      onSubmit={(e) => { e.preventDefault(); if (url) mutation.mutate(url); }}
    >
      <label htmlFor={fieldId} className={rowLabelTop}>Add a YouTube link</label>
      <div className="flex flex-col gap-1 flex-1 min-w-0">
        <div className="flex flex-col min-[480px]:flex-row gap-2">
          <input
            id={fieldId}
            type="url"
            value={link}
            onChange={(e) => { setLink(e.target.value); setError(null); }}
            disabled={disabled}
            placeholder="https://www.youtube.com/watch?v=..."
            aria-invalid={!!error}
            aria-describedby={[showOffNotice ? `${fieldId}-off` : '', error ? `${fieldId}-error` : ''].filter(Boolean).join(' ') || undefined}
            className={`${inputBase} flex-1 min-w-0`}
          />
          <button type="submit" disabled={disabled || mutation.isPending || !url} className={`${btnBase} ${btnPrimary}`}>
            {mutation.isPending ? 'Adding...' : 'Add'}
          </button>
        </div>
        {showOffNotice && <YouTubeOffNotice id={`${fieldId}-off`} className="text-xs text-muted-foreground" />}
        {error && <p id={`${fieldId}-error`} role="alert" className="text-xs text-destructive">{error}</p>}
      </div>
    </form>
  );
}

export default AddOneOffRow;
