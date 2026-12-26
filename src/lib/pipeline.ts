/**
 * Pipeline vocabulary.
 *
 * Stages are reported by the server (`projects.stage` / `job_events`). The UI must never invent
 * progress; it only renders what the worker last reported (UI-001, UI-002).
 */

export type ProjectStatus = 'queued' | 'processing' | 'completed' | 'failed' | 'cancelled';

export interface StageDefinition {
  key: string;
  label: string;
  description: string;
}

export const PIPELINE_STAGES: StageDefinition[] = [
  { key: 'ingesting', label: 'Ingesting media', description: 'Downloading and validating the source video.' },
  { key: 'transcribing', label: 'Transcribing audio', description: 'Speech recognition with word-level timestamps.' },
  { key: 'translating', label: 'Translating', description: 'Context-aware translation into the target language.' },
  { key: 'synthesizing', label: 'Synthesizing voice', description: 'Generating the dub with the selected voice.' },
  { key: 'aligning', label: 'Aligning timing', description: 'Fitting each line to its original time slot.' },
  { key: 'mixing', label: 'Mixing audio', description: 'Preserving background audio and normalising loudness.' },
  { key: 'muxing', label: 'Rendering video', description: 'Muxing the dub and subtitles into the final file.' },
];

export const TERMINAL_STATUSES: ProjectStatus[] = ['completed', 'failed', 'cancelled'];

export const STATUS_LABEL: Record<ProjectStatus, string> = {
  queued: 'Queued',
  processing: 'Processing',
  completed: 'Completed',
  failed: 'Failed',
  cancelled: 'Cancelled',
};

export function isTerminal(status: string | undefined): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled';
}

/** Index of the stage currently in progress, or -1 when it is not a known stage. */
export function stageIndex(stageKey: string | undefined): number {
  if (!stageKey) return -1;
  return PIPELINE_STAGES.findIndex((stage) => stage.key === stageKey);
}
