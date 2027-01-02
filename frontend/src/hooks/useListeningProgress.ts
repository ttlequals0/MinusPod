import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import { IS_DEMO } from '../demo/flag';

export interface SavedListening {
  positionSeconds: number;
  durationSeconds: number | null;
  played: boolean;
  // The media version the position was saved on; null or absent (entries saved before 3.0) if it was not known.
  mediaVersion: number | null;
  savedAt: number;
}

type Resumable = Pick<SavedListening, 'positionSeconds' | 'durationSeconds' | 'played'>;

export interface ListeningTarget {
  slug: string;
  episodeId: string;
  // The media version of the current cut, from the episode detail.
  mediaVersion?: number | null;
}

export interface ListeningProgressState {
  resumedAt: number;
  stale: boolean;
  played: boolean;
  resetPosition: () => void;
}

export const LISTENING_STORAGE_KEY = 'minuspod.webPlayerPositions';
export const SAVE_INTERVAL_MS = 30_000;
export const NEAR_END_SECONDS = 30;
export const SAVED_LIMIT = 50;
const MOVED_SECONDS = 1;

// Kept when storage is blocked, so a position still survives within the page session.
let memory: Record<string, SavedListening> = {};

function loadAll(): Record<string, SavedListening> {
  try {
    const raw = localStorage.getItem(LISTENING_STORAGE_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as Record<string, SavedListening> : {};
  } catch {
    return memory;
  }
}

export function readSaved(key: string): SavedListening | null {
  const entry = loadAll()[key];
  return entry && typeof entry.positionSeconds === 'number' ? entry : null;
}

export function rememberSaved(key: string, entry: SavedListening): void {
  const all = loadAll();
  delete all[key];
  all[key] = entry;
  const keys = Object.keys(all);
  for (const old of keys.slice(0, Math.max(0, keys.length - SAVED_LIMIT))) delete all[old];
  memory = all;
  try { localStorage.setItem(LISTENING_STORAGE_KEY, JSON.stringify(all)); } catch { /* memory only */ }
}

export function clearSavedListening(): void {
  memory = {};
  try { localStorage.removeItem(LISTENING_STORAGE_KEY); } catch { /* nothing stored */ }
}

// Where to resume: 0 for a played episode or one saved within 30 s of its end.
export function resumePosition(entry: Resumable | null | undefined, duration: number): number {
  if (!entry || entry.played) return 0;
  const length = duration > 0 ? duration : (entry.durationSeconds ?? 0);
  if (length > 0 && entry.positionSeconds >= length - NEAR_END_SECONDS) return 0;
  return entry.positionSeconds;
}

// An entry saved before media versions has no number, so it is never stale.
const isStale = (entry: SavedListening | null, mediaVersion: number | null | undefined) =>
  Boolean(entry && typeof entry.mediaVersion === 'number' && mediaVersion != null && entry.mediaVersion !== mediaVersion);

export function useListeningProgress(
  audioRef: RefObject<HTMLAudioElement | null>,
  target: ListeningTarget | undefined,
): ListeningProgressState {
  const slug = target?.slug;
  const episodeId = target?.episodeId;
  const mediaVersion = target?.mediaVersion ?? null;
  const versionRef = useRef(mediaVersion);
  useEffect(() => { versionRef.current = mediaVersion; }, [mediaVersion]);
  const startedRef = useRef(false);
  const lastSavedRef = useRef<{ position: number; played: boolean } | null>(null);
  const key = slug && episodeId ? `${slug}/${episodeId}` : null;
  const [state, setState] = useState<{ key: string | null; resumedAt: number; stale: boolean; played: boolean }>(() => ({
    key,
    resumedAt: 0,
    stale: false,
    played: Boolean(!IS_DEMO && key && readSaved(key)?.played),
  }));

  useEffect(() => {
    const audio = audioRef.current;
    startedRef.current = false;
    lastSavedRef.current = null;
    if (IS_DEMO || !audio || !key) return;
    let resumed = false;
    let timer: ReturnType<typeof setInterval> | undefined;

    const resume = () => {
      if (resumed || audio.readyState < 1) return;
      resumed = true;
      const entry = readSaved(key);
      if (audio.currentTime > MOVED_SECONDS) return;
      const at = resumePosition(entry, Number.isFinite(audio.duration) ? audio.duration : 0);
      if (at > 0) {
        audio.currentTime = at;
        setState({ key, resumedAt: at, stale: isStale(entry, versionRef.current), played: false });
      } else {
        setState({ key, resumedAt: 0, stale: false, played: Boolean(entry?.played) });
      }
    };

    const save = (played = audio.ended) => {
      if (!startedRef.current) return;
      const position = audio.currentTime;
      const finalPlayed = played || Boolean(lastSavedRef.current?.played && audio.ended);
      if (lastSavedRef.current && lastSavedRef.current.position === position && lastSavedRef.current.played === finalPlayed) return;
      lastSavedRef.current = { position, played: finalPlayed };
      rememberSaved(key, {
        positionSeconds: position,
        durationSeconds: Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : null,
        played: finalPlayed,
        mediaVersion: versionRef.current,
        savedAt: Date.now(),
      });
    };

    const stopTimer = () => { clearInterval(timer); timer = undefined; };
    const onPlay = () => {
      startedRef.current = true;
      setState((prev) => (prev.key === key && prev.played ? { ...prev, played: false } : prev));
      stopTimer();
      timer = setInterval(() => save(false), SAVE_INTERVAL_MS);
    };
    // Playback ending fires pause before ended; ended saves the played mark.
    const onPause = () => { stopTimer(); if (!audio.ended) save(false); };
    const onEnded = () => {
      stopTimer();
      setState({ key, resumedAt: 0, stale: false, played: true });
      save(true);
    };
    const onHide = () => { if (document.visibilityState === 'hidden') save(); };
    const onPageHide = () => save();

    audio.addEventListener('loadedmetadata', resume);
    audio.addEventListener('play', onPlay);
    audio.addEventListener('pause', onPause);
    audio.addEventListener('ended', onEnded);
    document.addEventListener('visibilitychange', onHide);
    window.addEventListener('pagehide', onPageHide);
    resume();

    return () => {
      stopTimer();
      save();
      audio.removeEventListener('loadedmetadata', resume);
      audio.removeEventListener('play', onPlay);
      audio.removeEventListener('pause', onPause);
      audio.removeEventListener('ended', onEnded);
      document.removeEventListener('visibilitychange', onHide);
      window.removeEventListener('pagehide', onPageHide);
    };
  }, [audioRef, key]);

  const resetPosition = useCallback(() => {
    const audio = audioRef.current;
    if (audio) audio.currentTime = 0;
    setState({ key, resumedAt: 0, stale: false, played: false });
    if (IS_DEMO || !key) return;
    lastSavedRef.current = { position: 0, played: false };
    rememberSaved(key, {
      positionSeconds: 0,
      durationSeconds: audio && Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : null,
      played: false,
      mediaVersion: versionRef.current,
      savedAt: Date.now(),
    });
  }, [audioRef, key]);

  const active = !IS_DEMO && state.key === key;
  return {
    resumedAt: active ? state.resumedAt : 0,
    stale: active ? state.stale : false,
    played: active ? state.played : false,
    resetPosition,
  };
}
