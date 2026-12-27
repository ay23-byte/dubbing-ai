/**
 * The Studio's editing primitives, tested without a browser (P09).
 *
 * The browser scenarios live in `tests/e2e` and run in CI; these tests pin the maths and the state
 * machines those scenarios rely on, so a regression fails in seconds instead of minutes.
 */
import { describe, expect, it } from 'vitest';
import { estimate, formatDuration, median, timingsFromRuns } from '../../src/lib/eta';
import { peaksFromBuffer } from '../../src/lib/waveform';

const STAGES = ['extract', 'asr', 'translate', 'render'];

const runs = [
  { stages: [{ stage: 'asr', metrics: { wall_seconds: 4 } }, { stage: 'translate', metrics: { wall_seconds: 2 } }, { stage: 'render', metrics: { wall_seconds: 8 } }] },
  { stages: [{ stage: 'asr', metrics: { wall_seconds: 6 } }, { stage: 'translate', metrics: { wall_seconds: 4 } }, { stage: 'render', metrics: { wall_seconds: 10 } }] },
  { stages: [{ stage: 'asr', metrics: { wall_seconds: 5 } }, { stage: 'translate', metrics: { wall_seconds: 3 } }, { stage: 'render', metrics: { wall_seconds: 9 } }] },
];

describe('measured completion estimates', () => {
  it('computes a median and ignores non-finite samples', () => {
    expect(median([4, 6, 5])).toBe(5);
    expect(median([1, Number.NaN, 3])).toBe(2);
    expect(median([])).toBeNull();
  });

  it('derives per-stage medians from recorded work, not from constants', () => {
    const timings = timingsFromRuns(runs);
    expect(timings).toEqual([
      { stage: 'asr', median_seconds: 5, samples: 3 },
      { stage: 'render', median_seconds: 9, samples: 3 },
      { stage: 'translate', median_seconds: 3, samples: 3 },
    ]);
  });

  it('refuses to estimate before there is enough evidence', () => {
    const timings = timingsFromRuns(runs.slice(0, 1)); // one sample per stage
    const result = estimate(STAGES, timings, { percent: 25, stage: 'asr', elapsed_seconds: 1 });
    expect(result).toBeNull();
  });

  it('sums the remaining stages once samples exist', () => {
    const timings = timingsFromRuns(runs);
    const result = estimate(STAGES, timings, { percent: 25, stage: 'asr', elapsed_seconds: 0 });
    expect(result).not.toBeNull();
    expect(result?.samples).toBe(3);
    // asr 5 + translate 3 + render 9
    expect(result?.remaining_seconds).toBe(17);
    expect(result?.provisional).toBe(false);
  });

  it('marks an estimate provisional when a remaining stage is unmeasured', () => {
    const timings = timingsFromRuns(runs).filter((timing) => timing.stage !== 'render');
    const result = estimate(STAGES, timings, { percent: 25, stage: 'asr', elapsed_seconds: 0 });
    expect(result?.provisional).toBe(true);
  });

  it('formats durations the way the UI prints them', () => {
    expect(formatDuration(9)).toBe('9s');
    expect(formatDuration(75)).toBe('1m 15s');
    expect(formatDuration(120)).toBe('2m');
    expect(formatDuration(3700)).toBe('1h 1m');
  });
});

describe('waveform peaks come from decoded audio', () => {
  it('normalises peaks to the loudest bucket and keeps the real duration', () => {
    const samples = new Float32Array(1000);
    for (let i = 0; i < samples.length; i += 1) samples[i] = i < 500 ? 0.2 : 0.8;
    const buffer = {
      duration: 12.5,
      numberOfChannels: 1,
      sampleRate: 48000,
      getChannelData: () => samples,
    } as unknown as AudioBuffer;
    const peaks = peaksFromBuffer(buffer, 10);
    expect(peaks.duration).toBe(12.5);
    expect(peaks.values).toHaveLength(10);
    expect(Math.max(...peaks.values)).toBe(1);
    expect(peaks.values[0]).toBeLessThan(peaks.values.at(-1) as number);
  });

  it('never divides by zero on silence', () => {
    const buffer = {
      duration: 1,
      numberOfChannels: 1,
      sampleRate: 48000,
      getChannelData: () => new Float32Array(100),
    } as unknown as AudioBuffer;
    const peaks = peaksFromBuffer(buffer, 8);
    expect(peaks.values.every((value) => Number.isFinite(value))).toBe(true);
  });
});
