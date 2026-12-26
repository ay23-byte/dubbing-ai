import { describe, expect, it } from 'vitest';
import {
  formatClock,
  formatSrtTime,
  formatVttTime,
  generateSRT,
  generateVTT,
} from '../src/lib/dubEngine';

/**
 * These serialisers are the only part of the current "engine" that performs real work and that
 * survives into the production pipeline (requirement DUB-011): subtitles will be regenerated from
 * measured speech timings, but the file format must stay byte-correct for players to accept it.
 */

interface Cue {
  index: number;
  start: string;
  end: string;
  text: string;
}

/** Minimal strict SRT reader used to prove our writer emits valid, re-parseable output. */
function parseSrt(input: string): Cue[] {
  const trimmed = input.trim();
  if (!trimmed) return [];
  const blocks = trimmed.split(/\n{2,}/);
  return blocks.map((block) => {
    const lines = block.split('\n');
    if (lines.length < 3) throw new Error('Malformed cue block: ' + block);
    const index = Number(lines[0]);
    const timing = lines[1].match(
      /^(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})$/,
    );
    if (!timing) throw new Error('Malformed SRT timing line: ' + lines[1]);
    if (!Number.isInteger(index) || index < 1) throw new Error('Bad cue index: ' + lines[0]);
    return { index, start: timing[1], end: timing[2], text: lines.slice(2).join('\n') };
  });
}

/** WEBVTT timings use `.` for milliseconds, not `,`. */
function parseVttCueTimings(input: string): string[] {
  return input
    .split('\n')
    .filter((line) => line.includes('-->'))
    .map((line) => line.trim());
}

const sub = (start: number, end: number, translated_text: string) => ({
  start_time: start,
  end_time: end,
  translated_text,
});

describe('time formatting', () => {
  it('formats SRT timestamps as HH:MM:SS,mmm', () => {
    expect(formatSrtTime(0)).toBe('00:00:00,000');
    expect(formatSrtTime(1.5)).toBe('00:00:01,500');
    expect(formatSrtTime(59.999)).toBe('00:00:59,999');
    expect(formatSrtTime(3599.999)).toBe('00:59:59,999');
    expect(formatSrtTime(3600)).toBe('01:00:00,000');
    expect(formatSrtTime(3661.5)).toBe('01:01:01,500');
  });

  it('rounds to the nearest millisecond and never emits an out-of-range component', () => {
    // 0.9999s must carry into the seconds field, not become "00:00:00,1000" (invalid SRT).
    expect(formatSrtTime(0.9999)).toBe('00:00:01,000');
    expect(formatVttTime(0.9999)).toBe('00:01.000');
    expect(formatSrtTime(0.0004)).toBe('00:00:00,000');

    // Regression: float subtraction made 3599.999 render as ",998" and drift from the audio.
    expect(formatSrtTime(3599.999)).toBe('00:59:59,999');
    expect(formatVttTime(3599.999)).toBe('59:59.999');

    for (const value of [0, 0.0005, 1.2345, 59.9999, 61.0001, 3599.999, 3661.5, 7200.123]) {
      const ms = Number(formatSrtTime(value).split(',')[1]);
      const seconds = Number(formatSrtTime(value).split(':')[2].split(',')[0]);
      expect(ms).toBeLessThan(1000);
      expect(seconds).toBeLessThan(60);
    }
  });

  it('formats WebVTT timestamps as [HH:]MM:SS.mmm', () => {
    expect(formatVttTime(0)).toBe('00:00.000');
    expect(formatVttTime(5.5)).toBe('00:05.500');
    expect(formatVttTime(125.25)).toBe('02:05.250');
    expect(formatVttTime(600)).toBe('10:00.000');
  });

  it('adds the mandatory hours component for media of one hour or longer', () => {
    // Regression: "90:00.000" is not a valid WebVTT timestamp; strict players drop the cue.
    expect(formatVttTime(3599.999)).toBe('59:59.999');
    expect(formatVttTime(3600)).toBe('01:00:00.000');
    expect(formatVttTime(5400.5)).toBe('01:30:00.500');
    expect(formatVttTime(7200)).toBe('02:00:00.000');
  });

  it('formats player clocks as MM:SS and lets minutes exceed 59', () => {
    expect(formatClock(0)).toBe('00:00');
    expect(formatClock(9.9)).toBe('00:09');
    expect(formatClock(59.9)).toBe('00:59');
    expect(formatClock(60)).toBe('01:00');
    expect(formatClock(3600)).toBe('60:00');
  });
});

describe('generateSRT', () => {
  it('emits valid, strictly-ordered cues that re-parse to the same values', () => {
    const cues = [
      sub(0, 1.5, 'Hello world'),
      sub(1.5, 3.25, 'Second line'),
      sub(3.25, 5, 'Third line'),
    ];
    const srt = generateSRT(cues);
    const parsed = parseSrt(srt);

    expect(parsed).toHaveLength(3);
    expect(parsed.map((c) => c.index)).toEqual([1, 2, 3]);
    expect(parsed.map((c) => c.text)).toEqual(['Hello world', 'Second line', 'Third line']);
    expect(parsed.map((c) => `${c.start} --> ${c.end}`)).toEqual([
      '00:00:00,000 --> 00:00:01,500',
      '00:00:01,500 --> 00:00:03,250',
      '00:00:03,250 --> 00:00:05,000',
    ]);
  });

  it('separates cues with a blank line and terminates with a single newline', () => {
    const srt = generateSRT([sub(0, 1, 'a'), sub(1, 2, 'b')]);
    expect(srt).toBe('1\n00:00:00,000 --> 00:00:01,000\na\n\n2\n00:00:01,000 --> 00:00:02,000\nb\n');
    expect(srt.endsWith('\n\n\n')).toBe(false);
  });

  it('never produces overlapping or non-monotonic cues for ordered input', () => {
    const cues = [sub(0, 0.5, 'one'), sub(0.5, 2, 'two'), sub(2, 2.75, 'three')];
    const parsed = parseSrt(generateSRT(cues));
    const toMs = (t: string) => {
      const [hms, ms] = t.split(',');
      const [h, m, s] = hms.split(':').map(Number);
      return ((h * 60 + m) * 60 + s) * 1000 + Number(ms);
    };
    for (let i = 1; i < parsed.length; i += 1) {
      expect(toMs(parsed[i].start)).toBeGreaterThanOrEqual(toMs(parsed[i - 1].end));
    }
  });

  it('preserves non-Latin text, RTL text and multi-line cue bodies verbatim', () => {
    const srt = generateSRT([
      sub(0, 2, 'नमस्ते दोस्तों, चैनल पर आपका स्वागत है!'),
      sub(2, 4, 'مرحباً بالجميع'),
      sub(4, 6, 'line one\nline two'),
    ]);
    const parsed = parseSrt(srt);
    expect(parsed[0].text).toBe('नमस्ते दोस्तों, चैनल पर आपका स्वागत है!');
    expect(parsed[1].text).toBe('مرحباً بالجميع');
    expect(parsed[2].text).toBe('line one\nline two');
  });

  it('returns an empty document for an empty cue list', () => {
    expect(generateSRT([])).toBe('');
  });
});

describe('generateVTT', () => {
  it('starts with the required WEBVTT header block', () => {
    expect(generateVTT([sub(0, 1, 'hello')]).startsWith('WEBVTT\n\n')).toBe(true);
  });

  it('uses dot millisecond separators, never commas', () => {
    const vtt = generateVTT([sub(0, 1.25, 'hello'), sub(1.25, 2.5, 'world')]);
    const timings = parseVttCueTimings(vtt);
    expect(timings).toEqual([
      '00:00.000 --> 00:01.250',
      '00:01.250 --> 00:02.500',
    ]);
    expect(timings.some((t) => t.includes(','))).toBe(false);
  });

  it('keeps cue text after the timing line so browsers can render it', () => {
    const vtt = generateVTT([sub(0, 1, 'नमस्ते')]);
    expect(vtt.split('\n')).toContain('नमस्ते');
  });

  it('emits only the header for an empty cue list', () => {
    expect(generateVTT([])).toBe('WEBVTT\n\n');
  });
});
