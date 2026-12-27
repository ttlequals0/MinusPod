import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { useRef } from 'react';
import type { ListeningProgress } from '../api/types';
import { clearSavedListening, DEVICE_ID_KEY, getDeviceId, rememberSaved, resumePosition, SAVE_INTERVAL_MS, savedHere, useListeningProgress } from './useListeningProgress';

const { mockSync, demo } = vi.hoisted(() => ({ mockSync: vi.fn(), demo: { on: false } }));
vi.mock('../api/listening', () => ({
  syncListening: (...a: unknown[]) => mockSync(...a),
}));
vi.mock('../demo/flag', () => ({ get IS_DEMO() { return demo.on; } }));

const entry = (over: Partial<ListeningProgress> = {}): ListeningProgress => ({
  slug: 'example-podcast', episodeId: 'a1b2c3d4e5f6', positionSeconds: 120, durationSeconds: 600, played: false,
  processedVersion: 1, currentProcessedVersion: 1, stale: false, changedAt: 1, deviceId: 'other', deleted: false, ...over,
});

describe('resumePosition', () => {
  it('resumes at the stored position', () => expect(resumePosition(entry(), 600)).toBe(120));
  it('starts at 0 with nothing stored', () => expect(resumePosition(null, 600)).toBe(0));
  it('starts at 0 for a played episode', () => expect(resumePosition(entry({ played: true }), 600)).toBe(0));
  it('starts at 0 within 30 seconds of the end', () => {
    expect(resumePosition(entry({ positionSeconds: 570 }), 600)).toBe(0);
    expect(resumePosition(entry({ positionSeconds: 569 }), 600)).toBe(569);
  });
  it('falls back to the stored duration when the audio has none yet', () => {
    expect(resumePosition(entry({ positionSeconds: 590 }), 0)).toBe(0);
  });
  it('still resumes a stale entry', () => expect(resumePosition(entry({ stale: true }), 600)).toBe(120));
});

describe('getDeviceId', () => {
  beforeEach(() => localStorage.clear());
  it('still makes and keeps an id where randomUUID is missing (plain HTTP)', () => {
    vi.stubGlobal('crypto', {});
    try {
      const first = getDeviceId();
      expect(first).toMatch(/^[0-9a-f]{16}$/);
      expect(localStorage.getItem(DEVICE_ID_KEY)).toBe(first);
      expect(getDeviceId()).toBe(first);
    } finally {
      vi.unstubAllGlobals();
    }
  });
  it('creates an id once and keeps it', () => {
    const first = getDeviceId();
    expect(first.length).toBeGreaterThan(0);
    expect(first.length).toBeLessThanOrEqual(64);
    expect(localStorage.getItem(DEVICE_ID_KEY)).toBe(first);
    expect(getDeviceId()).toBe(first);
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

function Harness({ audio, stored = null, onState }: {
  audio: HTMLAudioElement;
  stored?: ListeningProgress | null;
  onState?: (state: ReturnType<typeof useListeningProgress>) => void;
}) {
  const ref = useRef<HTMLAudioElement | null>(audio);
  const state = useListeningProgress(ref, { slug: 'example-podcast', episodeId: 'a1b2c3d4e5f6', stored });
  onState?.(state);
  return null;
}

const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });
const play = (audio: HTMLAudioElement) => act(() => { paused = false; audio.dispatchEvent(new Event('play')); });
const pause = (audio: HTMLAudioElement) => act(() => { paused = true; audio.dispatchEvent(new Event('pause')); });

beforeEach(() => {
  time = 0; paused = true; ended = false; demo.on = false;
  localStorage.clear();
  mockSync.mockReset();
  savedHere.clear();
  mockSync.mockResolvedValue({ cursor: 0, serverTime: 1, skipped: [] });
});
afterEach(() => vi.useRealTimers());

describe('useListeningProgress', () => {
  it('resumes at the stored position', async () => {
    render(<Harness audio={makeAudio()} stored={entry()} />);
    await flush();
    expect(time).toBe(120);
  });

  it('starts at 0 when nothing is stored', async () => {
    render(<Harness audio={makeAudio()} />);
    await flush();
    expect(time).toBe(0);
    expect(mockSync).not.toHaveBeenCalled();
  });

  it.each([[{ played: true }], [{ positionSeconds: 580 }]])('does not resume %j', async (over) => {
    render(<Harness audio={makeAudio()} stored={entry(over)} />);
    await flush();
    expect(time).toBe(0);
  });

  it('does not move playback the user already moved', async () => {
    time = 45;
    render(<Harness audio={makeAudio()} stored={entry()} />);
    await flush();
    expect(time).toBe(45);
  });

  it('prefers what this device just saved over an older stored entry', async () => {
    const audio = makeAudio();
    const first = render(<Harness audio={audio} stored={entry({ changedAt: 1 })} />);
    await flush();
    play(audio);
    time = 200;
    pause(audio);
    await flush();
    first.unmount();
    time = 0;
    render(<Harness audio={makeAudio()} stored={entry({ changedAt: 1 })} />);
    await flush();
    expect(time).toBe(200);
  });

  it('compares server time, so a fast browser clock does not beat a newer entry from another device', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(9_000_000_000_000);
    mockSync.mockResolvedValue({ cursor: 0, serverTime: 1000, skipped: [] });
    const audio = makeAudio();
    const first = render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 200;
    pause(audio);
    await flush();
    first.unmount();
    time = 0;
    render(<Harness audio={makeAudio()} stored={entry({ changedAt: 2000, positionSeconds: 300 })} />);
    await flush();
    vi.restoreAllMocks();
    expect(time).toBe(300);
  });

  it('does not count a save whose request failed', async () => {
    mockSync.mockRejectedValue(new Error('offline'));
    const audio = makeAudio();
    const first = render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 200;
    pause(audio);
    await flush();
    first.unmount();
    time = 0;
    render(<Harness audio={makeAudio()} stored={entry({ changedAt: 1, positionSeconds: 50 })} />);
    await flush();
    expect(time).toBe(50);
  });

  it('keeps at most the 50 most recently saved episodes', () => {
    const saved = { positionSeconds: 1, durationSeconds: null, played: false, changedAt: 1 };
    for (let i = 0; i < 51; i++) rememberSaved(`feed/${i}`, saved);
    rememberSaved('feed/1', saved);
    rememberSaved('feed/51', saved);
    expect(savedHere.size).toBe(50);
    expect(savedHere.has('feed/0')).toBe(false);
    expect(savedHere.has('feed/1')).toBe(true);
    expect(savedHere.has('feed/2')).toBe(false);
  });

  it('saves on pause with the device id and corrected-clock inputs', async () => {
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 61;
    pause(audio);
    expect(mockSync).toHaveBeenCalledTimes(1);
    const [body, keepalive] = mockSync.mock.calls[0];
    expect(keepalive).toBe(false);
    expect(body).toMatchObject({ deviceId: getDeviceId(), since: 0, pull: false });
    expect(body.progress[0]).toMatchObject({
      slug: 'example-podcast', episodeId: 'a1b2c3d4e5f6', positionSeconds: 61, played: false, durationSeconds: 600,
    });
  });

  it('saves every 30 seconds while playing', async () => {
    vi.useFakeTimers();
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 10;
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS); });
    time = 40;
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS); });
    expect(mockSync).toHaveBeenCalledTimes(2);
    expect(mockSync.mock.calls[1][0].since).toBe(0);
    time = 41;
    pause(audio);
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS * 3); });
    expect(mockSync).toHaveBeenCalledTimes(3);
  });

  it('marks played at the end, once', async () => {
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
    expect(mockSync).toHaveBeenCalledTimes(1);
    expect(mockSync.mock.calls[0][0].progress[0]).toMatchObject({ played: true, positionSeconds: 600 });
  });

  it('exposes resumed state, stale flag, and resets position to zero', async () => {
    const audio = makeAudio();
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    render(<Harness audio={audio} stored={entry({ positionSeconds: 185, stale: true })} onState={(s) => { latest = s; }} />);
    await flush();
    expect(time).toBe(185);
    expect(latest).toMatchObject({ resumedAt: 185, stale: true, played: false });
    act(() => { latest!.resetPosition(); });
    expect(time).toBe(0);
    expect(latest).toMatchObject({ resumedAt: 0, stale: false });
  });

  it('applies late-arriving stored progress before playback starts', async () => {
    const audio = makeAudio();
    const { rerender } = render(<Harness audio={audio} stored={null} />);
    await flush();
    expect(time).toBe(0);
    rerender(<Harness audio={audio} stored={entry({ positionSeconds: 210, changedAt: 50 })} />);
    await flush();
    expect(time).toBe(210);
  });

  it('saves with keepalive when the page is hidden or unloads', async () => {
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 30;
    act(() => { window.dispatchEvent(new Event('pagehide')); });
    expect(mockSync.mock.calls[0][1]).toBe(true);
  });

  it('saves nothing before playback starts, so a visit cannot overwrite the stored position', async () => {
    const { unmount } = render(<Harness audio={makeAudio()} stored={entry()} />);
    await flush();
    act(() => { window.dispatchEvent(new Event('pagehide')); });
    unmount();
    expect(mockSync).not.toHaveBeenCalled();
  });

  it('makes no request in the demo build', async () => {
    demo.on = true;
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    pause(audio);
    expect(mockSync).not.toHaveBeenCalled();
  });

  it('clears savedHere and ignores older out-of-order rememberSaved entries', () => {
    rememberSaved('feed/ep', { positionSeconds: 120, durationSeconds: 600, played: false, changedAt: 200 });
    rememberSaved('feed/ep', { positionSeconds: 50, durationSeconds: 600, played: false, changedAt: 100 });
    expect(savedHere.get('feed/ep')?.positionSeconds).toBe(120);
    clearSavedListening();
    expect(savedHere.size).toBe(0);
  });

  it('clears resumedAt and resets currentTime when remote stored marks the episode played before playback starts', async () => {
    const audio = makeAudio();
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    const { rerender } = render(
      <Harness audio={audio} stored={entry({ positionSeconds: 185, stale: true, changedAt: 10 })} onState={(s) => { latest = s; }} />,
    );
    await flush();
    expect(time).toBe(185);
    expect(latest).toMatchObject({ resumedAt: 185, stale: true, played: false });
    rerender(
      <Harness audio={audio} stored={entry({ positionSeconds: 600, played: true, changedAt: 20 })} onState={(s) => { latest = s; }} />,
    );
    await flush();
    expect(time).toBe(0);
    expect(latest).toMatchObject({ resumedAt: 0, stale: false, played: true });
  });

  it('leaves a scrubbed playhead alone when another device marks the episode played', async () => {
    const audio = makeAudio();
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    const { rerender } = render(<Harness audio={audio} stored={null} onState={(s) => { latest = s; }} />);
    await flush();
    time = 45;
    rerender(
      <Harness audio={audio} stored={entry({ positionSeconds: 600, played: true, changedAt: 20 })} onState={(s) => { latest = s; }} />,
    );
    await flush();
    expect(time).toBe(45);
    expect(latest).toMatchObject({ played: true });
  });

  it('does not fire a redundant save on unmount after resetPosition', async () => {
    const audio = makeAudio();
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    const { unmount } = render(
      <Harness audio={audio} stored={entry({ positionSeconds: 120 })} onState={(s) => { latest = s; }} />,
    );
    await flush();
    play(audio);
    act(() => { latest!.resetPosition(); });
    await flush();
    expect(mockSync).toHaveBeenCalledTimes(1);
    unmount();
    expect(mockSync).toHaveBeenCalledTimes(1);
  });

  it('keeps resumedAt visible during playback and clears played on play', async () => {
    const audio = makeAudio();
    let latest: ReturnType<typeof useListeningProgress> | null = null;
    render(<Harness audio={audio} stored={entry({ positionSeconds: 120 })} onState={(s) => { latest = s; }} />);
    await flush();
    expect(latest).toMatchObject({ resumedAt: 120, played: false });
    play(audio);
    expect(latest).toMatchObject({ resumedAt: 120, played: false });
  });

  it('ignores an older failed save catch after a newer save succeeds', async () => {
    let rejectFirst!: (err: Error) => void;
    mockSync
      .mockImplementationOnce(() => new Promise((_res, rej) => { rejectFirst = rej; }))
      .mockResolvedValueOnce({ cursor: 1, serverTime: 50, skipped: [] });
    const audio = makeAudio();
    const { unmount } = render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 30;
    pause(audio);
    time = 60;
    pause(audio);
    await flush();
    rejectFirst(new Error('timeout'));
    await flush();
    unmount();
    expect(mockSync).toHaveBeenCalledTimes(2);
  });
});
