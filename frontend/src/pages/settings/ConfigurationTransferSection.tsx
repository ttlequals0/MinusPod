import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import Checkbox from '../../components/Checkbox';
import { DemoDisabled } from '../../components/DemoDisabled';
import { useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  applyConfigImport,
  ConfigImportPreview,
  downloadRuntimeConfig,
  previewConfigImport,
  RuntimeConfigDocument,
  RuntimeConfigListening,
} from '../../api/configTransfer';
import { getErrorMessage } from '../../api/client';
import { btnBase, btnPrimary, btnSecondary, btnGhost } from '../../components/buttonStyles';
import { fileInputBase, selectBase, labelBase } from '../../components/fieldStyles';
import { subHeading, subCard } from '../../components/pageStyles';
import { plural } from '../../utils/format';

type Scope = 'everything' | 'global' | 'feeds';

interface ListeningCounts { progress: number; upNext: number; statistics: number; items: number; other: number }

const countOf = (value: unknown) => (Array.isArray(value) ? value.length : 0);

function describeCounts(counts: ListeningCounts, skipped = false): string {
  return [
    counts.progress > 0 ? plural(counts.progress, skipped ? 'position' : 'listening position') : null,
    counts.upNext > 0 ? (skipped ? 'Up next' : plural(counts.upNext, 'Up next item')) : null,
    counts.statistics > 0 ? plural(counts.statistics, 'statistics day') : null,
    counts.items > 0 ? plural(counts.items, 'shared item') : null,
    counts.other > 0 ? plural(counts.other, 'other field') : null,
  ].filter(Boolean).join(', ');
}

function countsOf(section: RuntimeConfigListening | undefined): ListeningCounts {
  return {
    progress: countOf(section?.progress),
    upNext: countOf(section?.upNext?.items),
    statistics: countOf(section?.statistics),
    items: countOf(section?.items),
    other: 0,
  };
}

// 3.0 files hold one section per username; a 2.x file holds a single section with no name.
function listeningSectionsOf(listening: RuntimeConfigDocument['listening']): { username: string | null; counts: ListeningCounts }[] {
  if (!listening) return [];
  if (listening.profiles && typeof listening.profiles === 'object') {
    return Object.entries(listening.profiles).map(([username, section]) => ({ username, counts: countsOf(section) }));
  }
  const counts = countsOf(listening);
  return Object.values(counts).some((count) => count > 0) ? [{ username: null, counts }] : [];
}

const PROFILE_PREFIX = 'listening.profiles.';
const FIELD_TAILS: [string, keyof ListeningCounts][] = [
  ['.upNext.items', 'upNext'], ['.upNext', 'upNext'], ['.progress', 'progress'], ['.statistics', 'statistics'], ['.items', 'items'],
];

// Reads the field from the right, so a username with dots needs no pattern; an unknown field counts as other.
function classifyListening(path: string): { username: string; key: keyof ListeningCounts } {
  const bare = path.replace(/\[\d+\]$/, '');
  const tail = FIELD_TAILS.find(([suffix]) => bare.endsWith(suffix));
  if (tail) return { username: bare.slice(0, -tail[0].length), key: tail[1] };
  const dot = bare.lastIndexOf('.');
  return { username: dot < 0 ? bare : bare.slice(0, dot), key: 'other' };
}

// Groups skipped labels by username: `listening.profiles.<username>.progress[3]` (3.0) or `listening.progress[3]` (2.x).
function skippedListeningOf(labels: string[]): { username: string | null; counts: ListeningCounts }[] {
  const groups = new Map<string | null, ListeningCounts>();
  for (const label of labels.filter((entry) => entry.startsWith('listening.'))) {
    const profile = label.startsWith(PROFILE_PREFIX);
    const { username, key } = classifyListening(profile ? label.slice(PROFILE_PREFIX.length) : label.slice('listening'.length));
    const owner = profile ? username : null;
    const counts = groups.get(owner) ?? { progress: 0, upNext: 0, statistics: 0, items: 0, other: 0 };
    counts[key] += 1;
    groups.set(owner, counts);
  }
  return [...groups].map(([username, counts]) => ({ username, counts }));
}

function ConfigurationTransferSection() {
  const queryClient = useQueryClient();
  const [downloadAcknowledged, setDownloadAcknowledged] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [document, setDocument] = useState<RuntimeConfigDocument | null>(null);
  const [scope, setScope] = useState<Scope>('everything');
  const [selectedFeeds, setSelectedFeeds] = useState<string[]>([]);
  const [preview, setPreview] = useState<ConfigImportPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [warnings, setWarnings] = useState<string[]>([]);
  const [reading, setReading] = useState(false);
  useUnsavedChanges(document !== null && !message);
  const fileGeneration = useRef(0);

  const handleFile = async (nextFile: File | null) => {
    const generation = ++fileGeneration.current;
    setFile(nextFile);
    setDocument(null);
    setPreview(null);
    setMessage('');
    setWarnings([]);
    setError('');
    setReading(false);
    if (!nextFile) return;
    try {
      if (nextFile.size > 10 * 1024 * 1024) {
        throw new Error('Configuration files must be no larger than 10 MiB.');
      }
      setReading(true);
      const parsed: unknown = JSON.parse(await nextFile.text());
      if (generation !== fileGeneration.current) return;
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('The selected file must contain a JSON object.');
      }
      const typed = parsed as RuntimeConfigDocument;
      if (typed.format !== 'minuspod-runtime-config' || !Array.isArray(typed.feeds)
        || !typed.feeds.every((feed) => feed && typeof feed === 'object'
          && typeof feed.slug === 'string' && feed.slug.length > 0
          && ['subscribed', 'local', 'recents', 'youtube'].includes(feed.feedType)
          && feed.settings && typeof feed.settings === 'object' && !Array.isArray(feed.settings))) {
        throw new Error('This is not a MinusPod runtime configuration file.');
      }
      const seenSlugs = new Set<string>();
      const uniqueFeeds = typed.feeds.filter((feed) => {
        if (seenSlugs.has(feed.slug)) return false;
        seenSlugs.add(feed.slug);
        return true;
      });
      const deduped: RuntimeConfigDocument = uniqueFeeds.length === typed.feeds.length
        ? typed
        : { ...typed, feeds: uniqueFeeds };
      setDocument(deduped);
      setSelectedFeeds(uniqueFeeds.map((feed) => feed.slug));
    } catch (err) {
      if (generation === fileGeneration.current) {
        setError(getErrorMessage(err, 'Could not read this configuration file.'));
      }
    } finally {
      if (generation === fileGeneration.current) setReading(false);
    }
  };

  const request = () => ({
    document: document!,
    scope,
    ...(scope === 'feeds' ? { selectedFeeds } : {}),
  });

  const handlePreview = async () => {
    if (!document) return;
    setBusy(true);
    setError('');
    setMessage('');
    setWarnings([]);
    try {
      setPreview(await previewConfigImport(request()));
    } catch (err) {
      setPreview(null);
      setError(getErrorMessage(err, 'Could not preview import.'));
    } finally {
      setBusy(false);
    }
  };

  const handleApply = async () => {
    if (!document || !preview) return;
    setBusy(true);
    setError('');
    setMessage('');
    setWarnings([]);
    try {
      const result = await applyConfigImport({ ...request(), previewToken: preview.previewToken });
      setMessage('Configuration imported.');
      setWarnings(result.warnings);
      setPreview(null);
      await queryClient.invalidateQueries();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not import configuration. The file and choices are still selected.'));
    } finally {
      setBusy(false);
    }
  };

  const toggleFeed = (slug: string) => {
    setSelectedFeeds((current) => current.includes(slug)
      ? current.filter((value) => value !== slug)
      : [...current, slug]);
    setPreview(null);
  };

  const listening = scope === 'everything' ? document?.listening : undefined;
  const listeningSections = listeningSectionsOf(listening);
  const skippedLabels = preview?.skippedUnknownSettings ?? [];
  const skippedListening = skippedListeningOf(skippedLabels);
  const unknownSettings = skippedLabels.filter((entry) => !entry.startsWith('listening.'));
  const legacyListening = listeningSections.length === 1 && listeningSections[0].username === null ? listeningSections[0] : null;

  return (
    <section className={`${subCard} mt-4 p-4`} aria-labelledby="config-transfer-title">
      <h4 id="config-transfer-title" className={subHeading}>
        Configuration import and export
      </h4>
      <p className="mt-1 text-xs text-muted-foreground">
        Export or merge global settings, feed configuration, and listening progress as JSON. Episodes, patterns, history and media are not included.
      </p>

      <div className="mt-3 rounded-lg border border-warning/40 bg-warning/10 p-3">
        <Checkbox
          className="items-start"
          checked={downloadAcknowledged}
          onChange={setDownloadAcknowledged}
          label="The export contains configured credentials and private feed URLs. It does not contain the administrator sign-in password."
        />
        <DemoDisabled>
          <button
            type="button"
            disabled={!downloadAcknowledged || downloading}
            onClick={async () => {
              setDownloading(true);
              setError('');
              try {
                await downloadRuntimeConfig();
              } catch (err) {
                setError(getErrorMessage(err, 'Could not export configuration.'));
              } finally {
                setDownloading(false);
              }
            }}
            className={`${btnBase} ${btnSecondary} mt-3`}
          >
            {downloading ? 'Preparing export...' : 'Download configuration JSON'}
          </button>
        </DemoDisabled>
      </div>

      <div className="mt-4 border-t border-border pt-4">
        <label htmlFor="config-import-file" className={labelBase}>
          Import configuration JSON
        </label>
        <input
          id="config-import-file"
          type="file"
          disabled={busy}
          accept="application/json,.json"
          onChange={(event) => { void handleFile(event.target.files?.[0] ?? null); }}
          className={`mt-2 ${fileInputBase}`}
        />
        {file && <p className="mt-1 break-all text-xs text-muted-foreground">Selected: {file.name}</p>}
        <label htmlFor="config-import-scope" className={`${labelBase} mt-3`}>Import scope</label>
        <select
          id="config-import-scope"
          value={scope}
          disabled={busy}
          onChange={(event) => { setScope(event.target.value as Scope); setPreview(null); }}
          className={`mt-1 w-full ${selectBase}`}
        >
          <option value="everything">Global, feeds and listening</option>
          <option value="global">Global settings only</option>
          <option value="feeds">Feeds only</option>
        </select>
        {scope === 'feeds' && document && (
          <fieldset disabled={busy} className="mt-3 max-h-48 overflow-y-auto rounded-lg border border-border bg-background p-3">
            <legend className="px-1 text-sm font-medium text-foreground">Select feeds</legend>
            <div className="flex gap-2 pb-2 text-xs">
              <button type="button" className={`${btnBase} ${btnGhost}`} onClick={() => { setSelectedFeeds(document.feeds.map((feed) => feed.slug)); setPreview(null); }}>Select all</button>
              <button type="button" className={`${btnBase} ${btnGhost}`} onClick={() => { setSelectedFeeds([]); setPreview(null); }}>Clear selection</button>
            </div>
            {document.feeds.map((feed) => (
              <Checkbox
                key={feed.slug}
                className="w-full"
                checked={selectedFeeds.includes(feed.slug)}
                onChange={() => toggleFeed(feed.slug)}
                label={<span className="min-w-0 break-all">{feed.slug}</span>}
              />
            ))}
          </fieldset>
        )}
        <DemoDisabled>
          <button
            type="button"
            disabled={!document || busy || reading || (scope === 'feeds' && selectedFeeds.length === 0)}
            onClick={() => { void handlePreview(); }}
            className={`${btnBase} ${btnSecondary} mt-3`}
          >
            {busy ? 'Working...' : 'Preview import'}
          </button>
        </DemoDisabled>
        {preview && (
          <div className={`${subCard} mt-3 p-3 text-sm text-foreground`}>
            <p>
              Preview: {plural(preview.changedSettings.length, 'changed setting')}, {plural(preview.addedFeeds.length, 'new feed')}, {plural(preview.updatedFeeds.length, 'updated feed')}
              {legacyListening ? `, ${describeCounts(legacyListening.counts)}` : ''}.
            </p>
            <ul className="mt-2 max-h-48 space-y-1 overflow-y-auto break-words">
              {preview.changedSettings.map(({ key, secret, clearsCredential, blockedByEnvCredential }) => (
                <li key={`setting-${key}`}>
                  Setting: {key}{secret ? ' (credential)' : ''}
                  {clearsCredential && <span className="ml-2 text-xs text-warning">stored key will be cleared</span>}
                  {blockedByEnvCredential && <span className="ml-2 text-xs text-warning">not changed, key is set by the environment</span>}
                </li>
              ))}
              {preview.addedFeeds.map((slug) => <li key={`new-${slug}`}>New feed: {slug}</li>)}
              {preview.updatedFeeds.map((slug) => <li key={`updated-${slug}`}>Update feed: {slug}</li>)}
              {listeningSections.filter((section) => section.username !== null).map((section) => (
                <li key={`listening-${section.username}`}>Listening for {section.username}: {describeCounts(section.counts) || 'nothing to import'}</li>
              ))}
            </ul>
            {legacyListening && <p className="mt-2 text-xs text-muted-foreground">This file has a single listening section, which imports into the first profile.</p>}
            <p className="mt-2 text-xs text-muted-foreground">Selected values merge into this instance and nothing else is removed. Credential values are never shown here.</p>
            {unknownSettings.length > 0 && <p className="mt-1 text-xs text-muted-foreground">Unknown settings skipped: {unknownSettings.join(', ')}</p>}
            {skippedListening.map((group) => (
              <p key={`skipped-${group.username ?? ''}`} className="mt-1 text-xs text-warning">
                Listening entries skipped{group.username !== null ? ` for ${group.username}` : ''} ({describeCounts(group.counts, true)}): matching episodes were not found on this instance or were invalid.
              </p>
            ))}
            {preview.warnings.map((item, idx) => <p key={`${idx}-${item}`} className="mt-1 text-xs text-warning">{item}</p>)}
            <DemoDisabled>
              <button
                type="button"
                disabled={busy}
                onClick={() => { void handleApply(); }}
                className={`${btnBase} ${btnPrimary} mt-3`}
              >
                {busy ? 'Applying...' : 'Apply import'}
              </button>
            </DemoDisabled>
          </div>
        )}
        {error && <p role="alert" className="mt-3 text-sm text-destructive">{error}</p>}
        {message && <p role="status" className="mt-3 text-sm text-success">{message}</p>}
        {warnings.map((warning, idx) => <p key={`${idx}-${warning}`} role="status" className="mt-2 text-sm text-warning">{warning}</p>)}
      </div>
    </section>
  );
}

export default ConfigurationTransferSection;
