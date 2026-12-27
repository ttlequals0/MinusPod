import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import { syncListening } from '../api/listening';
import type { ListeningProgress } from '../api/types';
import { IS_DEMO } from '../demo/flag';

type Resumable = Pick<ListeningProgress, 'positionSeconds' | 'durationSeconds' | 'played' | 'changedAt'> & {
  stale?: boolean;
};

export interface ListeningTarget {
  slug: string;
  episodeId: string;
  // The server's stored entry from the episode detail payload.
  stored?: ListeningProgress | null;
}

export interface ListeningProgressState {
  resumedAt: number;
  stale: boolean;
  played: boolean;
  resetPosition: () => void;
}

export const DEVICE_ID_KEY = 'minuspod.deviceId';
export const SAVE_INTERVAL_MS = 30_000;
export const NEAR_END_SECONDS = 30;
const MOVED_SECONDS = 1;

let memoryDeviceId: string | null = null;
const SAVED_HERE_LIMIT = 50;
// What this device last saved per episode, stamped with server time so it compares with the stored entry's changedAt.
export const savedHere = new Map<string, Resumable>();

export function rememberSaved(key: string, entry: Resumable): void {
  const prev = savedHere.get(key);
  if (prev && entry.changedAt < prev.changedAt) return;
  savedHere.delete(key);
  savedHere.set(key, entry);
  if (savedHere.size > SAVED_HERE_LIMIT) savedHere.delete(savedHere.keys().next().value as string);
}

export function clearSavedListening(): void {
  savedHere.clear();
}

// randomUUID needs a secure context, so plain HTTP installs fall back to a random hex id.
export function getDeviceId(): string {
  try {
    const stored = localStorage.getItem(DEVICE_ID_KEY);
    if (stored) return stored;
  } catch { /* storage blocked: keep the id in memory */ }
  memoryDeviceId ??= crypto.randomUUID?.() ?? Math.random().toString(16).slice(2, 18).padEnd(16, '0');
  try { localStorage.setItem(DEVICE_ID_KEY, memoryDeviceId); } catch { /* memory only */ }
  return memoryDeviceId;
}

// Where to resume: 0 for a played episode or one stored within 30 s of its end.
export function resumePosition(entry: Resumable | null | undefined, duration: number): number {
  if (!entry || entry.played) return 0;
  const length = duration > 0 ? duration : (entry.durationSeconds ?? 0);
  if (length > 0 && entry.positionSeconds >= length - NEAR_END_SECONDS) return 0;
  return entry.positionSeconds;
}

function pickEntry(key: string, stored: ListeningProgress | null | undefined): Resumable | null | undefined {
  const local = savedHere.get(key);
  return local && (!stored || local.changedAt >= stored.changedAt) ? local : stored;
}

export function useListeningProgress(
  audioRef: RefObject<HTMLAudioElement | null>,
  target: ListeningTarget | undefined,
): ListeningProgressState {
  const slug = target?.slug;
  const episodeId = target?.episodeId;
  const stored = target?.stored;
  const storedRef = useRef(stored);
  const startedRef = useRef(false);
  const appliedAtRef = useRef<number | null>(null);
  const appliedTimeRef = useRef<{ key: string; at: number } | null>(null);
  const lastSavedRef = useRef<{ position: number; played: boolean } | null>(null);
  const saveSeqRef = useRef(0);
  const key = slug && episodeId ? `${slug}/${episodeId}` : null;
  const initialEntry = !IS_DEMO && key ? pickEntry(key, stored) : null;
  const [state, setState] = useState<{ key: string | null; resumedAt: number; stale: boolean; played: boolean }>(() => ({
    key,
    resumedAt: 0,
    stale: false,
    played: Boolean(initialEntry?.played),
  }));

  useEffect(() => {
    storedRef.current = stored;
    if (IS_DEMO || !key) return;
    const audio = audioRef.current;
    const entry = pickEntry(key, stored);
    // Sync late-arriving progress from another device before the user starts listening.
    if (audio && audio.readyState >= 1 && !startedRef.current) {
      const currentChangedAt = entry?.changedAt ?? null;
      if (currentChangedAt !== appliedAtRef.current) {
        appliedAtRef.current = currentChangedAt;
        const at = resumePosition(entry, Number.isFinite(audio.duration) ? audio.duration : 0);
        if (at > 0 && audio.currentTime <= MOVED_SECONDS) {
          audio.currentTime = at;
          appliedTimeRef.current = { key, at };
          setState({ key, resumedAt: at, stale: Boolean(entry?.stale), played: false });
          return;
        }
        // A playhead this hook placed is not a user scrub.
        const untouched = audio.currentTime <= MOVED_SECONDS
          || (appliedTimeRef.current?.key === key && Math.abs(audio.currentTime - appliedTimeRef.current.at) < 0.5);
        if ((entry?.played || at === 0) && untouched) {
          audio.currentTime = 0;
          appliedTimeRef.current = null;
          setState({ key, resumedAt: 0, stale: false, played: Boolean(entry?.played) });
          return;
        }
      }
    }
    setState((prev) => {
      const played = Boolean(entry?.played);
      const at = resumePosition(entry, audio && Number.isFinite(audio.duration) ? audio.duration : 0);
      const clearResume = !startedRef.current && (played || at === 0);
      const nextResumedAt = prev.key === key && !clearResume ? prev.resumedAt : 0;
      const nextStale = prev.key === key && !clearResume ? prev.stale : false;
      if (prev.key === key && prev.played === played && prev.resumedAt === nextResumedAt && prev.stale === nextStale) return prev;
      return { key, resumedAt: nextResumedAt, stale: nextStale, played };
    });
  }, [audioRef, key, stored]);

  useEffect(() => {
    const audio = audioRef.current;
    startedRef.current = false;
    appliedAtRef.current = null;
    lastSavedRef.current = null;
    saveSeqRef.current += 1;
    if (IS_DEMO || !audio || !slug || !episodeId || !key) return;
    let resumed = false;
    let timer: ReturnType<typeof setInterval> | undefined;

    const resume = () => {
      if (resumed || audio.readyState < 1) return;
      resumed = true;
      const entry = pickEntry(key, storedRef.current);
      appliedAtRef.current = entry?.changedAt ?? null;
      if (audio.currentTime > MOVED_SECONDS) return;
      const at = resumePosition(entry, Number.isFinite(audio.duration) ? audio.duration : 0);
      if (at > 0) {
        audio.currentTime = at;
        appliedTimeRef.current = { key, at };
        setState({ key, resumedAt: at, stale: Boolean(entry?.stale), played: false });
      } else {
        setState({ key, resumedAt: 0, stale: false, played: Boolean(entry?.played) });
      }
    };

    const save = (keepalive: boolean, played = audio.ended) => {
      if (!startedRef.current) return;
      const position = audio.currentTime;
      const finalPlayed = played || Boolean(lastSavedRef.current?.played && audio.ended);
      if (lastSavedRef.current && lastSavedRef.current.position === position && lastSavedRef.current.played === finalPlayed) return;
      lastSavedRef.current = { position, played: finalPlayed };
      const seq = ++saveSeqRef.current;
      const now = Date.now();
      const duration = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : undefined;
      syncListening({
        deviceId: getDeviceId(),
        clientTime: now,
        since: 0,
        pull: false,
        progress: [{ slug, episodeId, positionSeconds: position, durationSeconds: duration, played: finalPlayed, changedAt: now }],
      }, keepalive).then((response) => {
        rememberSaved(key, {
          positionSeconds: position,
          durationSeconds: duration ?? null,
          played: finalPlayed,
          stale: false,
          changedAt: response.serverTime,
        });
      }).catch(() => {
        if (saveSeqRef.current === seq) lastSavedRef.current = null;
      });
    };

    const stopTimer = () => { clearInterval(timer); timer = undefined; };
    const onPlay = () => {
      startedRef.current = true;
      setState((prev) => (prev.key === key && prev.played ? { ...prev, played: false } : prev));
      stopTimer();
      timer = setInterval(() => save(false, false), SAVE_INTERVAL_MS);
    };
    // Playback ending fires pause before ended; ended saves the played mark.
    const onPause = () => { stopTimer(); if (!audio.ended) save(false, false); };
    const onEnded = () => {
      stopTimer();
      setState({ key, resumedAt: 0, stale: false, played: true });
      save(false, true);
    };
    const onHide = () => { if (document.visibilityState === 'hidden') save(true); };
    const onPageHide = () => save(true);

    audio.addEventListener('loadedmetadata', resume);
    audio.addEventListener('play', onPlay);
    audio.addEventListener('pause', onPause);
    audio.addEventListener('ended', onEnded);
    document.addEventListener('visibilitychange', onHide);
    window.addEventListener('pagehide', onPageHide);
    resume();

    return () => {
      stopTimer();
      save(true);
      audio.removeEventListener('loadedmetadata', resume);
      audio.removeEventListener('play', onPlay);
      audio.removeEventListener('pause', onPause);
      audio.removeEventListener('ended', onEnded);
      document.removeEventListener('visibilitychange', onHide);
      window.removeEventListener('pagehide', onPageHide);
    };
  }, [audioRef, slug, episodeId, key]);

  const resetPosition = useCallback(() => {
    const audio = audioRef.current;
    if (audio) audio.currentTime = 0;
    setState({ key, resumedAt: 0, stale: false, played: false });
    if (IS_DEMO || !slug || !episodeId || !key) return;
    lastSavedRef.current = { position: 0, played: false };
    const seq = ++saveSeqRef.current;
    const now = Date.now();
    const duration = audio && Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : undefined;
    syncListening({
      deviceId: getDeviceId(),
      clientTime: now,
      since: 0,
      pull: false,
      progress: [{ slug, episodeId, positionSeconds: 0, durationSeconds: duration, played: false, changedAt: now }],
    }, false).then((response) => {
      rememberSaved(key, {
        positionSeconds: 0,
        durationSeconds: duration ?? null,
        played: false,
        stale: false,
        changedAt: response.serverTime,
      });
    }).catch(() => {
      if (saveSeqRef.current === seq) lastSavedRef.current = null;
    });
  }, [audioRef, slug, episodeId, key]);

  const active = !IS_DEMO && state.key === key;
  return {
    resumedAt: active ? state.resumedAt : 0,
    stale: active ? state.stale : false,
    played: active ? state.played : false,
    resetPosition,
  };
}
