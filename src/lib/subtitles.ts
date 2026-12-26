/**
 * Subtitle serialisation. These functions are format-correctness only — they never invent text.
 * Cue text always comes from the pipeline's real transcript (see docs/ARCHITECTURE.md §4).
 */

export interface SubtitleCue {
  start_time: number;
  end_time: number;
  translated_text: string;
}

function splitMilliseconds(sec: number): { h: number; m: number; s: number; ms: number } {
  const totalMs = Math.max(0, Math.round(sec * 1000));
  return {
    h: Math.floor(totalMs / 3600000),
    m: Math.floor(totalMs / 60000) % 60,
    s: Math.floor(totalMs / 1000) % 60,
    ms: totalMs % 1000,
  };
}

const pad2 = (n: number) => String(n).padStart(2, '0');
const pad3 = (n: number) => String(n).padStart(3, '0');

export function formatClock(sec: number): string {
  const totalSeconds = Math.max(0, Math.floor(sec));
  const m = Math.floor(totalSeconds / 60);
  const s = totalSeconds % 60;
  return pad2(m) + ':' + pad2(s);
}

export function formatSrtTime(sec: number): string {
  const { h, m, s, ms } = splitMilliseconds(sec);
  return `${pad2(h)}:${pad2(m)}:${pad2(s)},${pad3(ms)}`;
}

export function formatVttTime(sec: number): string {
  // WebVTT: [HH:]MM:SS.mmm — hours become mandatory at one hour and minutes never exceed 59.
  const { h, m, s, ms } = splitMilliseconds(sec);
  const minutes = `${pad2(m)}:${pad2(s)}.${pad3(ms)}`;
  return h > 0 ? `${pad2(h)}:${minutes}` : minutes;
}

export function generateSRT(cues: SubtitleCue[]): string {
  return cues
    .map((cue, index) => `${index + 1}\n${formatSrtTime(cue.start_time)} --> ${formatSrtTime(cue.end_time)}\n${cue.translated_text}\n`)
    .join('\n');
}

export function generateVTT(cues: SubtitleCue[]): string {
  return (
    'WEBVTT\n\n' +
    cues.map((cue) => `${formatVttTime(cue.start_time)} --> ${formatVttTime(cue.end_time)}\n${cue.translated_text}\n`).join('\n')
  );
}

export function downloadFile(filename: string, content: string, mime = 'text/plain'): void {
  const blob = new Blob([content], { type: mime + ';charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}
