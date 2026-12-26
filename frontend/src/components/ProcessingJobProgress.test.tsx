import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import ProcessingJobProgress from './ProcessingJobProgress';

const job = {
  slug: 'example-podcast',
  episodeId: 'a1b2c3d4e5f6',
  title: 'The Daily Tech Show',
  podcastName: 'Example',
  stage: 'pass1:transcribing',
  progress: 20,
};

function renderJob(extra: Partial<typeof job> & { stageDetail?: unknown }) {
  render(
    <MemoryRouter>
      <ProcessingJobProgress job={{ ...job, ...extra } as never} elapsed={192} />
    </MemoryRouter>,
  );
}

describe('ProcessingJobProgress stage detail', () => {
  it('shows seconds as minutes before the percent', () => {
    renderJob({ stageDetail: { processed: 894, total: 2706, unit: 'seconds' } });
    expect(screen.getByText('14.9 / 45.1 min - 20% - 3m 12s')).toBeTruthy();
  });

  it('shows chunk counts', () => {
    renderJob({ stageDetail: { processed: 3, total: 12, unit: 'chunks' } });
    expect(screen.getByText('3 / 12 chunks - 20% - 3m 12s')).toBeTruthy();
  });

  it('keeps the plain line when the detail is absent or has no total', () => {
    renderJob({});
    expect(screen.getByText('20% - 3m 12s')).toBeTruthy();
  });

  it('ignores a zero total', () => {
    renderJob({ stageDetail: { processed: 0, total: 0, unit: 'seconds' } });
    expect(screen.getByText('20% - 3m 12s')).toBeTruthy();
  });

  it('renders a slim stage bar with its own label and clamped value', () => {
    renderJob({ stageDetail: { processed: 894, total: 2706, unit: 'seconds' } });
    const bar = screen.getByRole('progressbar', { name: 'Pass 1: Transcribing: 14.9 of 45.1 min' });
    expect(bar.getAttribute('aria-valuenow')).toBe(String(Math.max(0, Math.min(100, (894 / 2706) * 100))));
    expect(bar.getAttribute('aria-valuemin')).toBe('0');
    expect(bar.getAttribute('aria-valuemax')).toBe('100');
    expect(screen.getAllByRole('progressbar')).toHaveLength(2);
  });

  it('clamps an overshooting stage bar to 100', () => {
    renderJob({ stageDetail: { processed: 20, total: 12, unit: 'chunks' } });
    expect(screen.getByRole('progressbar', { name: 'Pass 1: Transcribing: 12 of 12 chunks' }).getAttribute('aria-valuenow')).toBe('100');
  });

  it('has no stage bar without detail', () => {
    renderJob({});
    expect(screen.getAllByRole('progressbar')).toHaveLength(1);
  });
});

describe('ProcessingJobProgress lane tag', () => {
  it('tags a stream-lane job', () => {
    renderJob({ lane: 'stream' } as never);
    expect(screen.getByText('Stream')).toBeTruthy();
  });

  it('adds nothing for main and light jobs', () => {
    renderJob({ lane: 'main' } as never);
    expect(screen.queryByText('Stream')).toBeNull();
    renderJob({ lane: 'light' } as never);
    expect(screen.queryByText('Stream')).toBeNull();
  });
});
