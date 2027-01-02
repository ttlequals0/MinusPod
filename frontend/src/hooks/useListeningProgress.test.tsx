import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { useRef, useState } from 'react';
import {
  clearSavedListening, LISTENING_STORAGE_KEY, readSaved, rememberSaved, resumePosition, SAVE_INTERVAL_MS, SAVED_LIMIT,
  useListeningProgress, type SavedListening,
} from './useListeningProgress';

const { demo } = vi.hoisted(() => ({ demo: { on: false } }));
vi.mock('../demo/flag', () => ({ get IS_DEMO() { return demo.on; } }));

const KEY = 'example-podcast/a1b2c3d4e5f6';
const entry = (over: Partial<SavedListening> = {}): SavedListening => ({
  positionSeconds: 120, durationSeconds: 600, played: false, mediaVersion: 1, savedAt: 1, ...over,
});

describe('resumePosition', () => {
  it('resumes at the saved position', () => expect(resumePosition(entry(), 600)).toBe(120));
  it('starts at 0 with nothing saved', () => expect(resumePosition(null, 600)).toBe(0));
  it('starts at 0 for a played episode', () => expect(resumePosition(entry({ played: true }), 600)).toBe(0));
  it('starts at 0 within 30 seconds of the end', () => {
    expect(resumePosition(entry({ positionSeconds: 570 }), 600)).toBe(0);
    expect(resumePosition(entry({ positionSeconds: 569 }), 600)).toBe(569);
  });
  it('falls back to the saved duration when the audio has none yet', () => {
    expect(resumePosition(entry({ positionSeconds: 590 }), 0)).toBe(0);
  });
});

describe('saved positions in local storage', () => {
  beforeEach(() => { clearSavedListening(); localStorage.clear(); });
  it('keeps at most the 50 most recently saved episodes', () => {
    for (let i = 0; i < SAVED_LIMIT + 1; i++) rememberSaved(`feed/${i}`, entry());
    rememberSaved('feed/1', entry());
    rememberSaved('feed/51', entry());
    const stored = JSON.parse(localStorage.getItem(LISTENING_STORAGE_KEY)!) as Record<string, unknown>;
    expect(Object.keys(stored)).toHaveLength(SAVED_LIMIT);
    expect(readSaved('feed/0')).toBeNull();
    expect(readSaved('feed/1')).not.toBeNull();
    expect(readSaved('feed/2')).toBeNull();
  });
  it('removes everything with clearSavedListening', () => {
    rememberSaved(KEY, entry());
    clearSavedListening();
    expect(localStorage.getItem(LISTENING_STORAGE_KEY)).toBeNull();
    expect(readSaved(KEY)).toBeNull();
  });
  it('ignores unreadable stored data', () => {
    localStorage.setItem(LISTENING_STORAGE_KEY, '[1,2');
    expect(readSaved(KEY)).toBeNull();
  });
});

let time = 0;
let paused = true;
let ended = false;

function makeAudio() {
  const audio = document.createElement('audio');
  Object.defineProperty(audio, 'currentTime', { configurable: true, get: () => time, set: (v: number) => { time = v; } });
  Object.defineProperty(audio, 'duration', { configurable: true, get: () => 600 });
  Object.defineProperty(audio, 'readyState', { configurable: true, get: () => 1 });
  Object.defineProperty(audio, 'ended', { configurable: true, get: () => ended });
  Object.defineProperty(audio, 'paused', { configurable: true, get: () => paused });
  return audio;
}

function Harness({ audio, saved, mediaVersion = 1, onState }: {
  audio: HTMLAudioElement;
  saved?: SavedListening | null;
  mediaVersion?: number | null;
  onState?: (state: ReturnType<typeof useListeningProgress>) => void;
}) {
  const ref = useRef<HTMLAudioElement | null>(audio);
  useState(() => { if (saved) rememberSaved(KEY, saved); });
  const state = useListeningProgress(ref, { slug: 'example-podcast', episodeId: 'a1b2c3d4e5f6', mediaVersion });
  onState?.(state);
  return null;
}

const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });
const play = (audio: HTMLAudioElement) => act(() => { paused = false; audio.dispatchEvent(new Event('play')); });
const pause = (audio: HTMLAudioElement) => act(() => { paused = true; audio.dispatchEvent(new Event('pause')); });

beforeEach(() => {
  time = 0; paused = true; ended = false; demo.on = false;
  clearSavedListening();
  localStorage.clear();
});
afterEach(() => vi.useRealTimers());

describe('useListeningProgress', () => {
  it('resumes at the saved position', async () => {
    render(<Harness audio={makeAudio()} saved={entry()} />);
    await flush();
    expect(time).toBe(120);
  });

  it('starts at 0 and stores nothing when nothing is saved', async () => {
    render(<Harness audio={makeAudio()} />);
    await flush();
    expect(time).toBe(0);
    expect(localStorage.getItem(LISTENING_STORAGE_KEY)).toBeNull();
  });

  it.each([[{ played: true }], [{ positionSeconds: 580 }]])('does not resume %j', async (over) => {
    render(<Harness audio={makeAudio()} saved={entry(over)} />);
    await flush();
    expect(time).toBe(0);
  });

  it('does not move playback the user already moved', async () => {
    time = 45;
    render(<Harness audio={makeAudio()} saved={entry()} />);
    await flush();
    expect(time).toBe(45);
  });

  it('saves the position on pause and resumes from it in a later visit', async () => {
    const audio = makeAudio();
    const first = render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 200;
    pause(audio);
    first.unmount();
    expect(readSaved(KEY)).toMatchObject({ positionSeconds: 200, durationSeconds: 600, played: false, mediaVersion: 1 });
    time = 0;
    render(<Harness audio={makeAudio()} />);
    await flush();
    expect(time).toBe(200);
  });

  it('saves every 30 seconds while playing', async () => {
    vi.useFakeTimers();
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 10;
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS); });
    expect(readSaved(KEY)?.positionSeconds).toBe(10);
    time = 40;
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS); });
    expect(readSaved(KEY)?.positionSeconds).toBe(40);
    time = 41;
    pause(audio);
    expect(readSaved(KEY)?.positionSeconds).toBe(41);
    time = 99;
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS * 3); });
    expect(readSaved(KEY)?.positionSeconds).toBe(41);
  });

  it('marks played at the end', async () => {
    const audio = makeAudio();
    const { unmount } = render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 600;
    ended = true;
    pause(audio);
    act(() => { audio.dispatchEvent(new Event('ended')); });
    act(() => { window.dispatchEvent(new Event('pagehide')); });
    unmount();
    expect(readSaved(KEY)).toMatchObject({ played: true, positionSeconds: 600 });
  });

  it('exposes the resumed position and resets it to zero', async () => {
    const audio = makeAudio();
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    render(<Harness audio={audio} saved={entry({ positionSeconds: 185 })} onState={(s) => { latest = s; }} />);
    await flush();
    expect(time).toBe(185);
    expect(latest).toMatchObject({ resumedAt: 185, stale: false, played: false });
    act(() => { latest!.resetPosition(); });
    expect(time).toBe(0);
    expect(latest).toMatchObject({ resumedAt: 0, stale: false });
    expect(readSaved(KEY)).toMatchObject({ positionSeconds: 0, played: false });
  });

  it('flags a position saved on a different cut as stale', async () => {
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    render(<Harness audio={makeAudio()} saved={entry({ positionSeconds: 185, mediaVersion: 1 })} mediaVersion={2} onState={(s) => { latest = s; }} />);
    await flush();
    expect(time).toBe(185);
    expect(latest).toMatchObject({ resumedAt: 185, stale: true });
  });

  it('does not flag a position as stale when either cut is unknown', async () => {
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    render(<Harness audio={makeAudio()} saved={entry({ mediaVersion: null })} mediaVersion={2} onState={(s) => { latest = s; }} />);
    await flush();
    expect(latest).toMatchObject({ resumedAt: 120, stale: false });
  });

  it('treats an entry saved with the old cut string as unknown, not stale', async () => {
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    const legacy = { positionSeconds: 90, durationSeconds: 600, played: false, cut: '/episodes/example-podcast/a1b2c3d4e5f6-v1.mp3', savedAt: 1 };
    render(<Harness audio={makeAudio()} saved={legacy as unknown as SavedListening} mediaVersion={2} onState={(s) => { latest = s; }} />);
    await flush();
    expect(latest).toMatchObject({ resumedAt: 90, stale: false });
  });

  it('saves when the page is hidden or unloads', async () => {
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 30;
    act(() => { window.dispatchEvent(new Event('pagehide')); });
    expect(readSaved(KEY)?.positionSeconds).toBe(30);
  });

  it('saves nothing before playback starts, so a visit cannot overwrite the saved position', async () => {
    const { unmount } = render(<Harness audio={makeAudio()} saved={entry()} />);
    await flush();
    time = 5;
    act(() => { window.dispatchEvent(new Event('pagehide')); });
    unmount();
    expect(readSaved(KEY)?.positionSeconds).toBe(120);
  });

  it('never stores anything in the demo build', async () => {
    demo.on = true;
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 20;
    pause(audio);
    expect(localStorage.getItem(LISTENING_STORAGE_KEY)).toBeNull();
  });

  it('makes no network request', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    const audio = makeAudio();
    const { unmount } = render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 20;
    pause(audio);
    unmount();
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });

  it('keeps resumedAt visible during playback and clears played on play', async () => {
    const audio = makeAudio();
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    render(<Harness audio={audio} saved={entry({ positionSeconds: 120 })} onState={(s) => { latest = s; }} />);
    await flush();
    expect(latest).toMatchObject({ resumedAt: 120, played: false });
    play(audio);
    expect(latest).toMatchObject({ resumedAt: 120, played: false });
  });

  it('reports a played episode as played without resuming it', async () => {
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    render(<Harness audio={makeAudio()} saved={entry({ positionSeconds: 600, played: true })} onState={(s) => { latest = s; }} />);
    await flush();
    expect(time).toBe(0);
    expect(latest).toMatchObject({ resumedAt: 0, stale: false, played: true });
  });
});
