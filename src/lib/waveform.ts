/**
 * Waveform peak extraction (P09).
 *
 * Kept out of the component so the maths is unit-testable and fast refresh keeps working. The peaks
 * are the real maximum amplitude of each bucket of decoded samples, normalised to the loudest bucket.
 */
export interface Peaks {
  values: number[];
  duration: number;
}

export const WAVE_BARS = 320;

export function peaksFromBuffer(buffer: AudioBuffer, bars = WAVE_BARS): Peaks {
  const channel = buffer.getChannelData(0);
  const bucket = Math.max(1, Math.floor(channel.length / bars));
  const values: number[] = [];
  for (let i = 0; i < bars; i += 1) {
    let peak = 0;
    const start = i * bucket;
    for (let j = 0; j < bucket; j += 1) {
      const sample = Math.abs(channel[start + j] ?? 0);
      if (sample > peak) peak = sample;
    }
    values.push(peak);
  }
  const loudest = Math.max(...values, 0.0001);
  return { values: values.map((value) => value / loudest), duration: buffer.duration };
}
